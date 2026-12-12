"""Per-run local report bundle; the raw build log stays private."""
import json
import os
import re
import stat
import uuid
import tempfile
import zipfile
from pathlib import Path
from .config import REPORT, PREVIOUS, SETUP_REPORT, KIT_REPORT, STATUSES
from .report import atomic_json, normalize_output, safe_evidence, parse_metrics, numeric_metrics

from scripts.public_release.privacy_gate import check_report

FOLDER = 'Rapport ODK'
SHARE = 'A_TRANSMETTRE.zip'

def report_folder(root):
    root = Path(root)
    # Public layout: only a structurally identified distribution; no links.
    if root.name == "Composants" and root.parent.name == "Script":
        public = root.parent.parent
        if (public / "Setup.exe").is_file() and (public / "ODK" / "ODK.exe").is_file():
            for folder in (public, public / "ODK", root.parent, root):
                if not ordinary(folder, directory=True): raise OSError("Dossier public non ordinaire.")
            return public / "ODK" / FOLDER
    return root / FOLDER

def share_folder(root):
    folder = report_folder(root)
    folder.mkdir(exist_ok=True)
    if not ordinary(folder, directory=True):
        raise OSError('Dossier de rapports non ordinaire.')
    return folder

def invalidate_share(root):
    path = share_folder(root) / SHARE
    if os.path.lexists(path):
        if not ordinary(path):
            raise OSError('Archive de transmission non ordinaire.')
        path.unlink()

def publish_share(root, target):
    folder = share_folder(root)
    path = folder / SHARE
    if os.path.lexists(path) and not ordinary(path):
        raise OSError('Archive de transmission non ordinaire.')
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=folder, prefix='.odk-', suffix='.zip', delete=False) as f:
            temp = Path(f.name)
        with zipfile.ZipFile(temp, 'w', compression=zipfile.ZIP_DEFLATED) as z:
            for name in (REPORT, SETUP_REPORT, PREVIOUS, KIT_REPORT, 'BUILD_RESUME.json', 'DERNIER_SETUP.json'):
                source = target / name
                if source.exists():
                    if not ordinary(source) or source.stat().st_size > 1024 * 1024:
                        raise OSError('Rapport non ordinaire ou trop volumineux.')
                    raw=source.read_bytes()
                    check_report(raw)
                    z.writestr(name,raw)
            current=check_report((target/REPORT).read_bytes())
            steps=current.get('steps',[])
            if not isinstance(steps,list): raise ValueError('Rapport invalide.')
            resume='O.R.B.I.T. — diagnostic local\nÉtat : '+str(current.get('status','NON_EXECUTE'))+'\n'
            for step in steps:
                if isinstance(step,dict): resume+=str(step.get('label','Contrôle'))+' : '+str(step.get('status','NON_EXECUTE'))+'\n'
            resume+='\nAucun envoi automatique. Consultez le JSON pour les mesures et les limites.\n'
            z.writestr('RESUME.txt',resume)
            z.writestr('INSTRUCTIONS_IA.txt', 'Analysez ODK_RAPPORT.json et BUILD_RESUME.json. Distinguez OK, ECHEC, NON_EXECUTE et PARTIEL ; ne déclarez pas les tests ignorés réussis. Résumez les anomalies par priorité, indiquez les fichiers et lignes prouvés, les mesures et limites. Ne demandez ni historique, ni identifiants, ni journal brut. Ne concluez pas à une qualification native absente.\n')
        with zipfile.ZipFile(temp) as z:
            if z.testzip() is not None or not {REPORT, 'BUILD_RESUME.json'} <= set(z.namelist()):
                raise OSError('Archive de transmission invalide.')
        os.replace(temp, path)
    finally:
        if temp is not None and temp.exists():
            temp.unlink()
    return path


def ordinary(path, *, directory=False):
    info = path.lstat()
    return (not getattr(info, 'st_file_attributes', 0) & 0x400
            and (stat.S_ISDIR(info.st_mode) if directory else
                 stat.S_ISREG(info.st_mode) and info.st_nlink == 1))


def bundle_path(root, run_id):
    return report_folder(root) / str(uuid.UUID(run_id))


def modular_build_summary(root, result):
    """Use the setup's structured evidence instead of exporting private log lines."""
    from .report import read_comparison_reference
    base=report_folder(root)/'SETUP'
    try:
        if not ordinary(report_folder(root),directory=True) or not ordinary(base,directory=True): return None
    except OSError: return None
    data=read_comparison_reference(base/'MODULAR_REPORT.json')
    if not isinstance(data,dict) or data.get('finished') is not True or data.get('status')!='OK': return None
    if data.get('mode') not in ('runtime_build','runtime_import','modular_update'): return None
    if data.get('native_probe')!='OK': return None
    pairs={'payload_id':'modular_payload_id','source_sha256':'source_sha256','harness_sha256':'test_suite_sha256','runtime_sha256':'modular_runtime_sha256'}
    if not all(isinstance(data.get(k),str) and re.fullmatch(r'[a-f0-9]{64}',data[k]) and data[k]==result.get(v) for k,v in pairs.items()): return None
    if result.get('modular_install_matches_sources') is not True or result.get('modular_runtime_unchanged_during_run') is not True: return None
    elapsed=data.get('elapsed_s'); stages=data.get('stage_seconds')
    if not isinstance(stages,dict) or set(stages)!={str(i) for i in range(7)}: return None
    if not all(type(v) in (int,float) and 0<=v<=86400 for v in [elapsed,*stages.values()]): return None
    tests=data.get('tests_executed')
    if type(tests) is not int or not 0<=tests<=1000000: return None
    return {'description':'Résumé SETUP modulaire correspondant au runtime actif et aux sources contrôlées.',
            'journal_brut_exporte':False,'disponible':True,'mode':data['mode'],'elapsed_s':elapsed,
            'stage_seconds':stages,'tests_executed':tests,'autotest_exe_ok':True,
            'empreinte_correspond_au_rapport':True,'runtime_reused':data.get('runtime_reused') is True,
            'runtime_imported':data.get('runtime_imported') is True}


def last_setup_summary(root, result):
    """Last setup is context, not a qualification; never include raw paths or logs."""
    from .report import read_comparison_reference
    base=report_folder(root)/'SETUP'
    try:
        if not ordinary(report_folder(root),directory=True) or not ordinary(base,directory=True): return None
        path=base/'SETUP_AUTO_REPORT.json'
        if not ordinary(path): return None
        data=read_comparison_reference(path)
        if not isinstance(data,dict) or data.get('finished') is not True: return None
        routes={'undecided','precompiled','classic','classic_incompatible_runtime','unchanged_classic','unchanged_modular','modular_update','modular_seed','modular_build'}
        if data.get('route') not in routes or data.get('status') not in ('OK','PARTIEL','ECHEC','ANNULE'): return None
        value={'description':'Dernier SETUP local ; contexte uniquement, pas une preuve de qualification ODK.',
               'route':data['route'],'status':data['status'],'finished':True}
        for k in ('selection_s','operation_s','elapsed_s'):
            v=data.get(k)
            if type(v) in (float,int) and 0<=v<=86400: value[k]=v
        if type(data.get('installation_only')) is bool: value['installation_only']=data['installation_only']
        value['empreintes_confirmees_par_odk']=False
        if data['route'].startswith('modular_') and data['status']=='OK':
            summary=modular_build_summary(root,result)
            if summary is not None: value['empreintes_confirmees_par_odk']=True
        return value
    except (OSError,ValueError,TypeError): return None


def build_summary(root, result):
    if result.get('modular_install_matches_sources') is True:
        return modular_build_summary(root,result) or {'description':'Aucun résumé SETUP modulaire correspondant au diagnostic.',
            'journal_brut_exporte':False,'disponible':False}
    path = root / 'BUILD_LOG.txt'
    data = {'description': 'Dernier journal local disponible ; peut correspondre à un autre essai.',
            'journal_brut_exporte': False, 'disponible': False}
    try:
        if not ordinary(path): return data
        with path.open('rb') as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 1024 * 1024))
            raw = normalize_output(f.read(1024 * 1024).decode('utf-8', errors='replace'))
    except OSError:
        return data
    sha = re.findall(r'^SHA-256 : ([0-9a-f]{64})$', raw, re.M)
    data.update(disponible=True, preuve=safe_evidence('build', raw),
                tests=numeric_metrics({k:v for k,v in (parse_metrics('build' if '=== Tests automatisés ===' in raw else 'tests',raw) if 'ODK_PARALLEL_INCOMPLETE' not in raw else {}).items() if k in ('tests','failures','errors','skipped','expected_failures','unexpected_successes')}),
                autotest_sources_ok='Autotest sources : code 0' in raw,
                autotest_exe_ok='Autotest EXE : code 0' in raw,
                publication_signalee=bool(sha and re.search(r'^REUSSITE :',raw,re.M)),
                exe_sha256=sha[-1] if sha else None,
                empreinte_correspond_au_rapport=bool(sha and sha[-1]==result.get('exe_sha256')))
    return data


def kit_summary(data, current):
    """Project only the last ODK-only campaign, tied to this exact release.

    No paths, raw logs, free text, or private evidence are copied.
    A failed or cancelled kit is retained as such, never replaced by a success.
    """
    try:
        keys=('orbit_version','odk_version','source_sha256','test_suite_sha256')
        if (data.get('mode')!='kit' or data.get('finished') is not True
                or data.get('history_copy_requested') is not False
                or not all(isinstance(current.get(k),str) and data.get(k)==current[k] for k in keys)
                or data.get('status') not in ('OK','PARTIEL','ECHEC','ANNULE')
                or [x.get('id') for x in data['steps']]!=['odk_unit','toolkit']):
            return None
        run_id=str(uuid.UUID(data['run_id']))
        steps=[]
        for step in data['steps']:
            state=step.get('status'); code=step.get('exit_code'); elapsed=step.get('elapsed_s')
            if state not in STATUSES or (code is not None and type(code) is not int): return None
            if type(elapsed) not in (int,float) or not 0<=elapsed<=3600: return None
            steps.append({'id':step['id'],'status':state,'exit_code':code,'elapsed_s':elapsed,
                          'metrics':numeric_metrics(step['metrics'])})
        if data['status']=='OK' and (not all(x['status']=='OK' and x['exit_code']==0 for x in steps)
                or data.get('source_unchanged_during_run') is not True or data.get('temp_cleanup_incomplete')
                or not steps[0]['metrics'].get('tests')
                or any(steps[0]['metrics'].get(k,0) for k in ('failures','errors','skipped','expected_failures','unexpected_successes'))): return None
        return {**{k:current[k] for k in keys},'run_id':run_id,'mode':'kit','finished':True,
                'history_copy_requested':False,'status':data['status'],'steps':steps,
                'source_unchanged_during_run':data.get('source_unchanged_during_run') is True,
                'temp_cleanup_incomplete':bool(data.get('temp_cleanup_incomplete'))}
    except (KeyError,AttributeError,TypeError,ValueError,OverflowError): return None


def saved_kit(root,current):
    if current.get('mode')=='kit': return kit_summary(current,current)
    path=root/KIT_REPORT
    try:
        if not ordinary(path) or path.stat().st_size>1024*1024: return None
        with path.open('rb') as f: raw=f.read(1024*1024+1)
        if len(raw)>1024*1024: return None
        return kit_summary(json.loads(raw),current)
    except (OSError,ValueError,TypeError,RecursionError): return None


def export_bundle(root, result):
    folder = share_folder(root)
    target = bundle_path(root, result['run_id'])
    target.mkdir()
    previous = root / PREVIOUS
    if previous.exists() and ordinary(previous) and previous.stat().st_size <= 1024 * 1024:
        try:
            old = json.loads(previous.read_text(encoding='utf-8'))
            if isinstance(old, dict) and old.get('finished') is True and isinstance(old.get('steps'), list):
                atomic_json(target / PREVIOUS, old)
        except (ValueError, UnicodeError):
            pass
    setup = root / SETUP_REPORT
    if result.get('mode') == 'setup' and result.get('status') == 'OK' and result.get('exe_matches_last_setup') is True:
        atomic_json(target / SETUP_REPORT, result)
    elif setup.exists() and ordinary(setup) and setup.stat().st_size <= 1024 * 1024:
        try:
            proof = json.loads(setup.read_text(encoding='utf-8'))
            keys = ('orbit_version', 'odk_version', 'source_sha256', 'test_suite_sha256', 'exe_sha256')
            if (isinstance(proof, dict) and proof.get('finished') is True
                    and proof.get('mode') == 'setup' and proof.get('status') == 'OK'
                    and all(result.get(k) is not None and proof.get(k) == result[k] for k in keys)):
                atomic_json(target / SETUP_REPORT, proof)
        except (ValueError, UnicodeError):
            pass
    kit=saved_kit(root,result)
    if kit is not None: atomic_json(target / KIT_REPORT,kit)
    setup_context=last_setup_summary(root,result)
    if setup_context is not None: atomic_json(target / 'DERNIER_SETUP.json',setup_context)
    atomic_json(target / 'BUILD_RESUME.json', build_summary(root, result))
    atomic_json(target / REPORT, result)
    publish_share(root, target)
    return target
