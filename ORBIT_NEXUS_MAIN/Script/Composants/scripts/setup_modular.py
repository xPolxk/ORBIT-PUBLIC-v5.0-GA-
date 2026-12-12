"""Portable modular Windows SETUP. First build is full; compatible updates avoid PyInstaller.
No claim of a native qualification unless the actual Windows gates passed.
Local SHA-256 receipts are integrity evidence, not signatures or publisher authentication.
"""
import argparse
import io
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from scripts import setup_cache, native_launcher
from scripts.build_windows import build_lock, run_stage, run_selftest, is_windows_executable
from scripts.odk_core.build_progress import BuildProgress, ConsoleProgress
from scripts.odk_core.setup_display import SetupDisplay
from scripts.odk_core.process import exclusive, execute
from scripts.odk_core.report import atomic_json, source_hash, harness_hash, file_hash, unittest_summary
from scripts.odk_core.config import KNOWN_WINDOWS_SKIPS, VERSION
from scripts.rd_modulaire import payload

RUNTIME = 'ORBIT_RUNTIME'
EXE = 'ORBIT-RD.exe'
RECEIPT = 'qualification-local.json'
EXPORT = 'QUALIFICATION_MODULAIRE.json'
REPORT = 'MODULAR_REPORT.json'
MAX_NATIVE_BYTES = 2 * 1024**3
MAX_NATIVE_FILES = 12000


def recipe_id(root, *, legacy=False, bis8=False):
    # Include the producer and every input used by the frozen bootstrap.
    h = hashlib.sha256()
    for name in ('bootstrap.py', 'payload.py', 'runtime.spec'):
        raw = (root/'scripts'/'rd_modulaire'/(('runtime_legacy.spec' if legacy else 'runtime_bis8.spec' if bis8 else name) if name=='runtime.spec' else name)).read_bytes()
        h.update(name.encode()); h.update(b'\0'); h.update(raw); h.update(b'\0')
    h.update(setup_cache.PYINSTALLER.encode())
    h.update((root/'orbit'/'assets'/'orbit.ico').read_bytes())
    return h.hexdigest()


def selected_recipe(root, folder=None):
    current=recipe_id(root)
    if folder is not None and os.path.lexists(folder):
        # Only the exact recipe shipped in BIS.4/5 can be reused. An arbitrary
        # old manifest does not authorize an incompatible runtime.
        try:
            if not payload.plain(folder,True): return current
            record=payload.read_json(folder/payload.RUNTIME,2*1024*1024)
            known=record.get('recipe_sha256')
            if known=='5cee2b0cf38f63feb0917e3c46425e06aba0bd05f37086461750d21ad169ed96' and recipe_id(root,legacy=True)==known:
                return known
            if known=='a4b35fd7af510140430f7cccb5011e6cf706dcceccda6c404fba38c549c5df25' and recipe_id(root,bis8=True)==known:
                return known
        except (OSError,ValueError,TypeError,AttributeError): pass
    return current


def identity(root, *, seed=None):
    files = payload.read_files(root, source=True)
    m = payload.manifest_for(files)
    return {'source_sha256': source_hash(root), 'harness_sha256': harness_hash(root),
            'payload_id': m['payload_id'], 'dependency_contract': m['dependency_contract'],
            'recipe_sha256': selected_recipe(root, root/RUNTIME if os.path.lexists(root/RUNTIME) else seed)}


def native_inventory(folder):
    # Ignore only explicitly known mutable setup metadata/payload tree; the actual
    # binary and all files under _internal are hashed, no linked paths allowed.
    if not payload.plain(folder, True):
        raise ValueError('Runtime non ordinaire.')
    allowed_root = {EXE, '_internal', payload.RUNTIME, payload.PAYLOADS, payload.POINTER, RECEIPT}
    unexpected = {p.name for p in folder.iterdir()} - allowed_root
    if unexpected:
        raise ValueError('Fichier supplémentaire dans le runtime.')
    exe = folder/EXE
    internal = folder/'_internal'
    if not payload.plain(exe):
        raise ValueError('Runtime Windows absent ou invalide.')
    if not is_windows_executable(exe):
        raise ValueError('Runtime Windows absent ou invalide.')
    if not payload.plain(internal, True):
        raise ValueError('Runtime Windows absent ou invalide.')
    paths = [exe]
    for base, dirs, names in os.walk(internal, followlinks=False):
        base = Path(base)
        for name in dirs:
            if not payload.plain(base/name, True):
                raise ValueError('Lien dans le runtime.')
        for name in names:
            p = base/name
            if not payload.plain(p):
                raise ValueError('Fichier runtime non ordinaire.')
            paths.append(p)
            if len(paths) > MAX_NATIVE_FILES:
                raise ValueError('Runtime trop volumineux.')
    if sum(p.stat().st_size for p in paths) > MAX_NATIVE_BYTES:
        raise ValueError('Runtime trop volumineux.')
    result = {}
    seen = set()
    for p in sorted(paths, key=lambda p:p.relative_to(folder).as_posix()):
        name = p.relative_to(folder).as_posix()
        if name.casefold() in seen:
            raise ValueError('Fichier runtime dupliqué.')
        seen.add(name.casefold())
        result[name] = file_hash(p)
    return result


def runtime_manifest(folder, wanted):
    return {'format': 1, 'recipe_sha256': wanted['recipe_sha256'],
            'dependency_contract': wanted['dependency_contract'],
            'machine': platform.machine().lower(), 'native_files': native_inventory(folder)}


def checked_runtime(folder, wanted):
    if not payload.plain(folder, True): raise ValueError('Runtime non ordinaire.')
    record = payload.read_json(folder/payload.RUNTIME, 2*1024*1024)
    if (not isinstance(record,dict) or record.get('format')!=1 or
            record.get('recipe_sha256')!=wanted['recipe_sha256'] or
            record.get('dependency_contract')!=wanted['dependency_contract'] or
            record.get('machine')!=platform.machine().lower()):
        raise ValueError('Contrat natif modifié : un nouveau runtime est nécessaire.')
    if record != runtime_manifest(folder, wanted):
        raise ValueError('Runtime incompatible ou altéré. Conservez-le et utilisez un nouveau dossier pour reconstruire.')
    return payload.digest(payload.canonical(record))


def receipt_for(wanted, counts):
    return {'format':1, 'kind':'windows_modular_gates_ok', **wanted, 'tests':counts['tests'],
            'skipped':counts.get('skipped',0)}


def matching_receipt(record, wanted):
    return (isinstance(record, dict) and set(record) == set(wanted)|{'format','kind','tests','skipped'}
            and type(record['format']) is int and record['format']==1
            and record['kind']=='windows_modular_gates_ok'
            and all(record[k]==v for k,v in wanted.items())
            and type(record['tests']) is int and type(record['skipped']) is int
            and 0<=record['skipped']<record['tests'] and record['skipped']<=len(KNOWN_WINDOWS_SKIPS))


def load_receipt(path, wanted):
    try:
        record = payload.read_json(path, 8192)
        return record if matching_receipt(record, wanted) else None
    except (OSError, ValueError, TypeError, KeyError):
        return None


def installation_receipt(wanted):
    return {'format':1, 'kind':'windows_modular_install_only', **wanted, 'native_probe':'OK'}


def load_install_receipt(path, wanted):
    """Installation evidence is deliberately NOT a qualification receipt."""
    full=load_receipt(path,wanted)
    if full is not None: return full
    try:
        record=payload.read_json(path,8192)
        return record if record==installation_receipt(wanted) else None
    except (OSError,ValueError,TypeError,KeyError): return None


def suite_counts(raw):
    parsed = unittest_summary(raw)
    if not parsed or not parsed[0]:
        raise RuntimeError('Preuve positive de la suite complète absente.')
    counts = parsed[1]
    if counts.get('tests',0)<=0 or any(counts.get(k,0) for k in ('failures','errors','expected_failures','unexpected_successes')):
        raise RuntimeError('Suite incomplète ou résultats inattendus.')
    # The Windows suite is allowed only the known platform-dependent skips.
    skips = counts.get('skipped',0)
    if skips:
        ids = set()
        for match in re.finditer(r'^(test_[A-Za-z0-9_]+) \((tests\.test_[A-Za-z0-9_]+\.[A-Za-z0-9_]+(?:\.test_[A-Za-z0-9_]+)?)\) \.\.\. skipped(?: |$)', raw, re.M):
            name = match[2]
            ids.add(name if name.endswith('.'+match[1]) else name+'.'+match[1])
        if len(ids)!=skips or not ids<=KNOWN_WINDOWS_SKIPS:
            raise RuntimeError('Tests ignorés non autorisés ou preuve manquante.')
    return counts


def prepare_python(root, log, *, include_odk=True):
    venv = root/'.build-venv'
    python = venv/'Scripts'/'python.exe'
    if os.path.lexists(venv) and not payload.plain(venv, True):
        raise ValueError('Environnement non ordinaire.')
    if not python.is_file():
        run_stage('Création de l’environnement isolé',[sys.executable,'-m','venv',venv],log,root)
    setup_cache.dependencies(python,root,log,run_stage,slim=True,include_odk=include_odk)
    return python


def qualify(root, python, log):
    # Full discovery, no selection or silent reduction. Capture the complete
    # summary, including identities of allowed Windows-specific skips.
    class Tee:
        def __init__(self): self.buffer=io.StringIO()
        def write(self, text): self.buffer.write(text); return log.write(text)
        def flush(self): log.flush()
    tee=Tee()
    run_stage('Tests unitaires complets',[python,root/'scripts'/'run_tests.py','--parallel'],tee,root)
    counts=suite_counts(tee.buffer.getvalue())
    # A release manifest is advisory unless tied to these exact inputs.
    try:
        declared=payload.read_json(root/'docs'/'QUALIFICATION_MANIFEST.json',8192)
        if (declared.get('source_sha256'),declared.get('test_suite_sha256'))==(source_hash(root),harness_hash(root)):
            if declared.get('tests_passed')!=counts['tests']:
                raise RuntimeError('Le nombre de tests ne correspond pas au manifeste exact.')
    except (OSError,ValueError,TypeError,AttributeError): pass
    return counts


def compile_runtime(root, python, work, log, wanted):
    spec=root/'scripts'/'rd_modulaire'/'runtime.spec'
    run_stage('Construction unique du runtime natif',[python,'-m','PyInstaller','--noconfirm','--workpath',work/'work','--distpath',work/'dist',spec],log,root,
              extra_env={'PYINSTALLER_CONFIG_DIR':str(work/'cache')})
    candidate=work/'dist'/'ORBIT-RD'
    atomic_json(candidate/payload.RUNTIME, runtime_manifest(candidate,wanted))
    return candidate


def import_runtime(seed, root, work, wanted):
    if (root/RUNTIME).exists(): raise ValueError('Runtime local déjà présent.')
    fingerprint=checked_runtime(seed,wanted)
    record=payload.read_json(seed/payload.RUNTIME,2*1024*1024)
    candidate=work/'native-import'; candidate.mkdir()
    for name in record['native_files']:
        # Names are derived from a verified directory inventory, not arbitrary archive entries.
        source=seed/name; target=candidate/name
        if not payload.plain(source): raise ValueError('Fichier donneur non ordinaire.')
        target.parent.mkdir(parents=True,exist_ok=True); shutil.copyfile(source,target)
    atomic_json(candidate/payload.RUNTIME,record)
    if checked_runtime(candidate,wanted)!=fingerprint or checked_runtime(seed,wanted)!=fingerprint:
        raise ValueError('Runtime donneur modifié pendant copie.')
    return candidate


def probe(candidate, pid, path, log, *, installation_only=False):
    with tempfile.TemporaryDirectory(prefix='orbit-modular-probe-') as tmp:
        report=Path(tmp)/'native.txt'
        env=os.environ.copy(); env.pop('ORBIT_INSTALL_PROBE',None)
        if installation_only: env['ORBIT_INSTALL_PROBE']=str(report)
        result=subprocess.run([str(candidate/EXE),'--rd-payload',pid,'--selftest',str(report)],cwd=candidate,
                              stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=120,env=env)
        if result.stdout:
            log.write(result.stdout.decode('utf-8',errors='replace')); log.flush()
        print('Autotest natif : code '+str(result.returncode),flush=True)
        expected='Démarrage vérifié : code 0' if installation_only else 'Autotest terminé : code 0'
        if not report.is_file() or result.returncode or report.read_text(encoding='utf-8').strip()!=expected:
            raise RuntimeError('Autotest natif du candidat modulaire échoué.')


def deploy(root, log, tracker, *, trusted=False, build_fn=compile_runtime, prepare_fn=None,
           qualify_fn=qualify, source_fn=run_selftest, probe_fn=probe, seed=None, install_only=False):
    """Called under both build locks. Atomic pointer is the sole activation gate."""
    if prepare_fn is None:
        prepare_fn=lambda r,l: prepare_python(r,l,include_odk=not install_only)
    dest=root/RUNTIME
    with tracker.stage(0):
        wanted=identity(root,seed=seed)
        cold=not os.path.lexists(dest)
        runtime_id=None if cold else checked_runtime(dest,wanted)
        local=None if cold else load_receipt(dest/RECEIPT,wanted)
        provided=load_receipt(root/EXPORT,wanted) if trusted else None
        if trusted and provided is None:
            raise ValueError('Qualification fournie absente, altérée ou d’une autre version.')
        prior=local or provided
        if seed is not None and not cold: raise ValueError('Runtime local déjà présent.')
        mode=('runtime_import' if seed is not None else 'runtime_build') if cold else 'modular_update'
    with tempfile.TemporaryDirectory(prefix='.orbit-modular-',dir=root) as tmp:
        work=Path(tmp)
        with tracker.stage(1):
            if not cold and install_only: print('Runtime compatible : environnement Python conservé, aucune installation.',flush=True)
            python=prepare_fn(root,log) if (cold and seed is None) or (prior is None and not install_only) else None
        # Same independent gates as the classic build; overlap them when useful.
        if prior is not None:
            with tracker.stage(2): counts={'tests':prior['tests'],'skipped':prior['skipped']}
            with tracker.stage(3): pass
        elif install_only:
            with tracker.stage(2):
                print('Tests unitaires réservés à ODK : non exécutés.',flush=True); counts=None
            with tracker.stage(3): print('Autotest des sources réservé à ODK.',flush=True)
        elif os.environ.get('ORBIT_SETUP_SERIAL')!='1' and (os.cpu_count() or 1)>=8:
            buffer=io.StringIO()
            with ThreadPoolExecutor(max_workers=1) as pool:
                def source_task():
                    t=time.monotonic()
                    try: source_fn(work/'source.probe',buffer,command=[python,root/'app.py'],label='Autotest sources',output=None)
                    finally: tracker.measurements['source_probe_wall_s']=round(time.monotonic()-t,3)
                future=pool.submit(source_task)
                with tracker.stage(2): counts=qualify_fn(root,python,log)
                with tracker.stage(3):
                    try: future.result()
                    finally: log.write(buffer.getvalue()); log.flush()
        else:
            with tracker.stage(2): counts=qualify_fn(root,python,log)
            with tracker.stage(3): source_fn(work/'source.probe',log,command=[python,root/'app.py'],label='Autotest sources')
        with tracker.stage(4):
            if not cold: print('Réutilisation du runtime local : PyInstaller non exécuté.',flush=True)
            candidate=(import_runtime(seed,root,work,wanted) if seed is not None else build_fn(root,python,work,log,wanted)) if cold else dest
            if cold: runtime_id=checked_runtime(candidate,wanted)
        with tracker.stage(5):
            print('Préparation du nouveau code ORBIT et autotest du candidat.',flush=True)
            pid=payload.stage(root,candidate)
            path=candidate/payload.PAYLOADS/pid  # stage has already verified the content
            if pid!=wanted['payload_id']:
                raise ValueError('Sources modifiées pendant la préparation.')
            if install_only and counts is None:
                probe_fn(candidate,pid,path,log,installation_only=True)
            else:
                probe_fn(candidate,pid,path,log)
        with tracker.stage(6):
            print('Vérification finale des empreintes et activation.',flush=True)
            if checked_runtime(candidate,wanted)!=runtime_id or identity(root,seed=seed)!=wanted:
                raise ValueError('Sources, contrôles ou runtime modifiés pendant l’autotest.')
            record=installation_receipt(wanted) if counts is None else receipt_for(wanted,counts)
            # Receipt is evidence for the exact tested payload. An interrupted
            # pointer switch leaves the old payload usable and never qualifies new sources.
            atomic_json(work/RECEIPT,record)
            os.replace(work/RECEIPT,candidate/RECEIPT)
            # Reuse the prototype's atomic pointer writer, without repeating the native probe.
            payload.activate(candidate,pid)
            if cold:
                os.rename(candidate,dest)
    return {'mode':mode,'runtime_reused':not cold,'runtime_imported':seed is not None,'qualification_reused':prior is not None,
            'qualification_origin':'local' if local else 'trusted_producer' if provided else 'installation_only' if counts is None else 'local_full',
            'tests_executed':0 if prior or counts is None else counts['tests'], 'qualified_tests':None if counts is None else counts['tests'],
            'qualified_skipped':None if counts is None else counts.get('skipped',0),'native_probe':'OK','probe_kind':'startup_smoke' if install_only and counts is None else 'full_selftest','payload_id':pid,
            'source_sha256':wanted['source_sha256'],'harness_sha256':wanted['harness_sha256'],
            'runtime_sha256':runtime_id}


def worker(root, progress, result_path, trusted, seed=None, install_only=False):
    if os.name!='nt' or sys.version_info<(3,11):
        print('Windows et Python 3.11+ requis pour le SETUP.'); return 2
    tracker=None
    try:
        with exclusive(root),build_lock(root):
            with (root/'MODULAR_LOCAL.log').open('w',encoding='utf-8') as log:
                tracker=BuildProgress(progress,timings=True,timing_log=log)
                data=deploy(root,log,tracker,trusted=trusted,seed=seed,install_only=install_only)
                tracker.finish()
                data['stage_seconds']=tracker.measurements
                atomic_json(result_path,data)
        return 0
    except (OSError,ValueError,RuntimeError,TypeError,KeyError,SyntaxError,subprocess.SubprocessError) as exc:
        print(f'SETUP modulaire refusé : {exc}',flush=True)
        if tracker is not None:
            try: atomic_json(result_path,{'stage_seconds':tracker.measurements})
            except OSError: pass
        return 1


def export_qualification(root):
    wanted=identity(root)
    dest=root/RUNTIME
    checked_runtime(dest,wanted)
    record=load_receipt(dest/RECEIPT,wanted)
    if record is None or payload.resolve(dest).name!=wanted['payload_id']:
        raise ValueError('Aucune qualification modulaire locale exacte.')
    atomic_json(root/EXPORT,record)



def authorize_odk_export(root, report):
    """Promote an exact native ODK campaign to a local packaging receipt.

    This is not a GA certification or signature. Only the known platform
    skips and the optional GPU probe may be absent. Caller holds both locks.
    """
    from scripts.odk_core.report import usable_baseline, _baseline_tests
    wanted=identity(root); dest=root/RUNTIME
    fingerprint=checked_runtime(dest,wanted)
    active=payload.resolve(dest)
    if (not usable_baseline(report) or report.get('mode') not in ('complet','regression')
            or report.get('odk_version')!=VERSION or report.get('environment',{}).get('systeme')!='Windows'
            or report.get('source_sha256')!=wanted['source_sha256']
            or report.get('test_suite_sha256')!=wanted['harness_sha256']
            or report.get('modular_payload_id')!=wanted['payload_id'] or active.name!=wanted['payload_id']
            or report.get('modular_runtime_sha256')!=fingerprint
            or report.get('modular_exe_sha256')!=file_hash(dest/EXE)
            or report.get('modular_install_matches_sources') is not True
            or report.get('modular_runtime_unchanged_during_run') is not True
            or load_install_receipt(dest/RECEIPT,wanted) is None):
        raise ValueError('Campagne ODK native exacte requise.')
    steps={step['id']:step for step in report['steps']}
    if len(steps)!=len(report['steps']): raise ValueError('Étapes ODK dupliquées.')
    for key in ('toolkit','qt','native','exe','benchmark','soak','endurance'):
        if steps.get(key,{}).get('status')!='OK' or steps[key].get('exit_code')!=0:
            raise ValueError('Contrôle ODK obligatoire non validé : '+key)
    for key,step in steps.items():
        if key not in ('tests','gpu') and step.get('status')!='OK':
            raise ValueError('Contrôle ODK incomplet : '+key)
        if key=='gpu' and step.get('status') not in ('OK','NON_EXECUTE'):
            raise ValueError('Contrôle GPU en échec.')
    from scripts.odk_core.report import version_of_app
    skips=_baseline_tests(report)
    counts={'tests':steps['tests']['metrics']['tests'],'skipped':len(skips)}
    expected=payload.read_json(root/'docs'/'QUALIFICATION_MANIFEST.json',8192)
    if (expected.get('version')!=version_of_app(root) or expected.get('version')!=report.get('orbit_version')
            or expected.get('odk_version')!=VERSION or expected.get('source_sha256')!=wanted['source_sha256']
            or expected.get('test_suite_sha256')!=wanted['harness_sha256']
            or type(expected.get('tests_passed')) is not int or expected['tests_passed']!=counts['tests']):
        raise ValueError('Manifeste de qualification exact absent ou incompatible.')
    progress=report.get('test_progress',{})
    if any(type(progress.get(k)) is not int or progress[k]!=v for k,v in {'discovered':counts['tests'],'passed':counts['tests']-counts['skipped'],'skipped':counts['skipped'],'failed':0,'expected_failures':0}.items()):
        raise ValueError('Compteurs de tests incohérents.')
    from scripts.qualify_rc import NATIVE, RC4_NATIVE, number
    native=steps['native']['metrics']; tm=steps['tests']['metrics']; soak=steps['soak']['metrics']; bench=steps['benchmark']['metrics']; end=steps['endurance']['metrics']
    if not all(type(native.get(k)) is int and native[k]==1 for k in (*NATIVE,*RC4_NATIVE)):
        raise ValueError('Preuves Win32/COM incomplètes.')
    if not (number(tm.get('coverage_core_lines_pct'),95,100) and number(tm.get('coverage_lines_pct'),70,100)
            and soak.get('seconds')==86400 and soak.get('expected')==soak.get('duration')==85392 and number(soak.get('max_pending'),0,15)
            and bench.get('rows')==100000 and all(number(bench.get(k)) for k in ('insertion_s','recent_s','deep_s','search_s','export_s'))
            and number(end.get('wall_seconds'),15) and number(end.get('samples'),1)):
        raise ValueError('Preuves de qualification ODK incomplètes.')
    if report.get('history_copy_requested') is True:
        cm=steps.get('copy',{}).get('metrics',{})
        if cm.get('schema')!=1 or not number(cm.get('traces')) or not number(cm.get('intervals')):
            raise ValueError('Copie historique non qualifiée.')
    if identity(root)!=wanted or checked_runtime(dest,wanted)!=fingerprint or payload.resolve(dest).name!=active.name:
        raise ValueError('Version modifiée pendant la qualification.')
    atomic_json(dest/RECEIPT,receipt_for(wanted,counts))
    return counts


def portable_kit_files(root):
    """Strictly enumerated source/ODK files, no diagnostics, history or arbitrary docs."""
    files=payload.read_files(root,source=True)
    for folder in ('scripts','tests'):
        base=root/folder
        if not payload.plain(base,True): raise ValueError('Dossier du kit non ordinaire.')
        for path,dirs,names in os.walk(base,followlinks=False):
            path=Path(path); dirs[:]=[d for d in dirs if d!='__pycache__']
            for name in dirs:
                if not payload.plain(path/name,True): raise ValueError('Lien dans le kit.')
            for name in names:
                item=path/name
                if item.suffix not in ('.py','.ps1','.spec','.c','.go'): continue
                if not payload.plain(item) or item.stat().st_size>2*1024**2: raise ValueError('Fichier du kit non ordinaire.')
                files[item.relative_to(root).as_posix()]=item.read_bytes()
    if not payload.plain(root/'docs',True): raise ValueError('Dossier docs non ordinaire.')
    recipe='docs/RECETTE_GA_WINDOWS_RC2.md' if (root/'docs'/'RECETTE_GA_WINDOWS_RC2.md').exists() else 'docs/RECETTE_GA_WINDOWS_BIS9.md'
    for name in ('SETUP_EXE.bat','ODK.bat','requirements-odk.txt','README.md','docs/QUALIFICATION_MANIFEST.json',recipe):
        path=root/name
        if not payload.plain(path) or path.stat().st_size>1024*1024: raise ValueError('Document du kit invalide.')
        files[name]=path.read_bytes()
    if len(files)>4096 or sum(map(len,files.values()))>32*1024**2: raise ValueError('Kit trop volumineux.')
    return files


def portable_notice(include_odk):
    """Canonical user-facing instructions; verified like the launcher."""
    text = ('O.R.B.I.T. modulaire portable — lancez ORBIT.exe (Windows x64) ou '
            'LANCER.bat en secours. Aucun Python externe requis pour le lancement. '
            'Utilisez exclusivement un producteur de confiance ; les empreintes ne '
            'sont pas une signature. Les données utilisateur ne sont pas incluses.\n')
    if include_odk:
        text += ('ODK inclus : Python 3.11+ requis seulement pour le kit de '
                 'diagnostic et le SETUP depuis les sources.\n')
    return text.encode('utf-8')


def export_runtime(root, *, include_odk=False, output=None):
    """Export only the current tested runtime and its active payload; no user data."""
    wanted=identity(root); dest=root/RUNTIME
    if platform.machine().lower() not in ('amd64','x86_64'):
        raise ValueError('Export avec lanceur natif réservé à Windows x64.')
    fingerprint=checked_runtime(dest,wanted)
    record=load_receipt(dest/RECEIPT,wanted)
    active=payload.resolve(dest)
    if record is None or active.name!=wanted['payload_id']:
        raise ValueError('Runtime non qualifié pour ces sources exactes.')
    manifest=payload.verify(active,wanted['payload_id'],wanted['dependency_contract'])
    native=payload.read_json(dest/payload.RUNTIME,2*1024*1024)['native_files']
    launcher=root/'LANCER.bat'
    if not payload.plain(launcher): raise ValueError('Lanceur absent ou non ordinaire.')
    kit=portable_kit_files(root) if include_odk else {}
    if output is None:
        output=root/('ORBIT_MODULAIRE_PORTABLE_ODK.zip' if include_odk else 'ORBIT_MODULAIRE_PORTABLE.zip')
    else:
        output=Path(output)
        if not payload.plain(output.parent,True) or os.path.lexists(output):
            raise ValueError('Destination de staging non exclusive.')
    with tempfile.TemporaryDirectory(prefix='.orbit-export-runtime-',dir=root) as tmp:
        archive=Path(tmp)/'portable.zip'
        with zipfile.ZipFile(archive,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=1) as z:
            z.write(launcher,'LANCER.bat')
            z.writestr('ORBIT.exe',native_launcher.launcher_bytes())
            z.writestr('.orbit-launch-mode',b'modular\r\n')
            for name in native:
                z.write(dest/name,RUNTIME+'/'+name)
            for name in (payload.RUNTIME,payload.POINTER,RECEIPT):
                z.write(dest/name,RUNTIME+'/'+name)
            for name in sorted([*manifest['files'],'manifest.json']):
                z.write(active/name,RUNTIME+'/'+payload.PAYLOADS+'/'+active.name+'/'+name)
            z.writestr(EXPORT,payload.canonical(record))
            for name,raw in sorted(kit.items()): z.writestr(name,raw)
            z.writestr('LIRE_AVANT.txt', portable_notice(include_odk))
        with zipfile.ZipFile(archive) as z:
            if z.testzip() is not None: raise ValueError('Archive portable corrompue.')
            if z.read('ORBIT.exe')!=native_launcher.launcher_bytes() or z.read('.orbit-launch-mode')!=b'modular\r\n': raise ValueError('Lanceur exporté altéré.')
            if any(z.read(name)!=raw for name,raw in kit.items()): raise ValueError('Kit exporté altéré.')
            if z.read('LIRE_AVANT.txt') != portable_notice(include_odk): raise ValueError('Notice exportée altérée.')
            # Validate the archive content, not merely the source directory.
            for name,expected in native.items():
                h=hashlib.sha256()
                with z.open(RUNTIME+'/'+name) as stream:
                    for block in iter(lambda:stream.read(1024*1024),b''): h.update(block)
                if h.hexdigest()!=expected: raise ValueError('Fichier runtime modifié pendant export.')
            for name,expected in manifest['files'].items():
                raw=z.read(RUNTIME+'/'+payload.PAYLOADS+'/'+active.name+'/'+name)
                if payload.digest(raw)!=expected['sha256']: raise ValueError('Payload modifié pendant export.')
            if json.loads(z.read(RUNTIME+'/'+payload.POINTER))!={'payload_id':active.name}: raise ValueError('Pointeur modifié pendant export.')
            if payload.digest(payload.canonical(json.loads(z.read(RUNTIME+'/'+payload.RUNTIME))))!=fingerprint: raise ValueError('Manifeste runtime modifié pendant export.')
            if json.loads(z.read(RUNTIME+'/'+RECEIPT))!=record or json.loads(z.read(RUNTIME+'/'+payload.PAYLOADS+'/'+active.name+'/manifest.json'))!=manifest: raise ValueError('Preuve modifiée pendant export.')
        if checked_runtime(dest,wanted)!=fingerprint or identity(root)!=wanted or payload.resolve(dest).name!=active.name or (include_odk and portable_kit_files(root)!=kit):
            raise ValueError('Sources, kit ou runtime modifiés pendant export.')
        os.replace(archive,output)
    return output

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--trusted-qualification',action='store_true',help='Réutilise explicitement une qualification issue d’un producteur de confiance.')
    p.add_argument('--export-qualification',action='store_true')
    p.add_argument('--export-runtime',action='store_true')
    p.add_argument('--reuse-runtime',type=Path,help='Réutilise un runtime local de confiance, avec qualification complète des nouvelles sources.')
    p.add_argument('--install-only',action='store_true',help='Installation sans suite de qualification ; conserve le contrôle natif.')
    p.add_argument('--worker',nargs=2,metavar=('PROGRESS','RESULT'))
    args=p.parse_args()
    if os.name!='nt':
        print('NON_EXECUTE : Windows requis.'); return 2
    if args.worker:
        return worker(ROOT,Path(args.worker[0]),Path(args.worker[1]),args.trusted_qualification,args.reuse_runtime,args.install_only)
    if args.export_runtime:
        try:
            with exclusive(ROOT),build_lock(ROOT): output=export_runtime(ROOT)
            print('Archive portable qualifiée : '+output.name); return 0
        except (OSError,ValueError,RuntimeError,zipfile.BadZipFile) as exc:
            print(f'Export refusé : {exc}'); return 1
    if args.export_qualification:
        try:
            with exclusive(ROOT),build_lock(ROOT): export_qualification(ROOT)
            print('Qualification exportée : '+EXPORT+' (intégrité locale, pas une signature).'); return 0
        except (OSError,ValueError,RuntimeError) as exc:
            print(f'Export refusé : {exc}'); return 1
    if args.trusted_qualification:
        print('Réutilisation explicite de la qualification d’un producteur de confiance. SHA-256 n’est pas une signature.')
    started=time.monotonic()
    with tempfile.TemporaryDirectory(prefix='orbit-modular-report-') as temp:
        temp=Path(temp); progress=temp/'progress.json'; result=temp/'result.json'
        panel=ConsoleProgress(progress,panel=SetupDisplay(),started=started,stages=('Vérification runtime','Environnement','Qualification (ODK séparé)' if args.install_only else 'Qualification des tests','Autotest sources (différé)' if args.install_only else 'Autotest sources','Runtime natif','Autotest candidat','Activation'))
        try:
            cmd=[sys.executable,Path(__file__).resolve(),'--worker',progress,result]
            if args.trusted_qualification: cmd.append('--trusted-qualification')
            if args.install_only: cmd.append('--install-only')
            if args.reuse_runtime is not None: cmd.extend(['--reuse-runtime',args.reuse_runtime.resolve()])
            status,rc,raw,elapsed=execute(cmd,ROOT,dict(os.environ,PYTHONUTF8='1',PYTHONIOENCODING='utf-8'),1800,threading.Event(),progress=panel,on_line=panel.feed)
        finally: panel.close()
        data={}
        try: data=payload.read_json(result,16384)
        except (OSError,ValueError):
            if status=='OK' and rc==0: status='ECHEC'
        if not isinstance(data,dict): data={}; status='ECHEC'
        if status=='OK' and data.get('native_probe')!='OK': status='ECHEC'
        report={'format':1,'run_id':str(uuid.uuid4()),'odk_version':VERSION,'status':status,'finished':True,'elapsed_s':round(time.monotonic()-started,3),**data}
        # Distinct diagnostic; do not overwrite or imitate the classic ODK qualification.
        atomic_json(ROOT/REPORT,report)
        with tempfile.TemporaryDirectory(prefix='.modular-report-',dir=ROOT) as folder:
            out=Path(folder)/'report.zip'
            with zipfile.ZipFile(out,'w',compression=zipfile.ZIP_DEFLATED) as z: z.write(ROOT/REPORT,REPORT)
            os.replace(out,ROOT/'A_TRANSMETTRE_MODULAIRE.zip')
        if status!='OK':
            print('Ancien runtime / ORBIT.exe conservé si présent.'); return 1
        print(f"{data['mode']} : {report['elapsed_s']:.2f} s. Lancez LANCER.bat.")
        print('Rapport : A_TRANSMETTRE_MODULAIRE.zip'); return 0


if __name__=='__main__':
    sys.exit(main())
