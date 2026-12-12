"""Single portable SETUP entry point. Local integrity is not publisher authentication."""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
import uuid
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path: sys.path.insert(0,str(ROOT))
from scripts import setup_fast, setup_modular as modular, prebuilt_bundle, native_launcher
from scripts.build_windows import build_lock
from scripts.odk_core.process import exclusive
from scripts.odk_core.report import atomic_json
from scripts.odk_core.config import VERSION, REPORT as ODK_REPORT
from scripts.rd_modulaire import payload

MODE_FILE='.orbit-launch-mode'
REPORT='SETUP_AUTO_REPORT.json'
SHARE='A_TRANSMETTRE_SETUP.zip'


def choose(root, *, classic=False, precompiled=False, seed=None, force_modular=False, install_only=False, verification=None):
    """Called under both existing build locks. No automatic trust in imported evidence."""
    if precompiled: return 'precompiled'
    if classic: return 'classic'
    dest=root/modular.RUNTIME
    if os.path.lexists(dest):
        wanted=modular.identity(root)
        if seed is not None: raise ValueError('Runtime local déjà présent : import refusé.')
        if not payload.plain(dest,True): raise ValueError('Runtime non ordinaire.')
        record=payload.read_json(dest/payload.RUNTIME,2*1024*1024)
        if not isinstance(record,dict) or record.get('format')!=1:
            raise ValueError('Manifeste runtime invalide.')
        # Incompatible runtime stays untouched; choose a fresh classic candidate.
        import platform
        if any(record.get(k)!=v for k,v in {'recipe_sha256':wanted['recipe_sha256'],
                'dependency_contract':wanted['dependency_contract'],'machine':platform.machine().lower()}.items()):
            if force_modular or install_only: raise ValueError('Runtime local incompatible : conservez-le et utilisez un dossier neuf pour reconstruire. Le mode --classic reste disponible pour la qualification complète.')
            if setup_fast.verified(root) or prebuilt_bundle.verified_install(root): return 'unchanged_classic'
            return 'classic_incompatible_runtime'
        receipt=(modular.load_install_receipt if install_only else modular.load_receipt)(dest/modular.RECEIPT,wanted)
        if receipt is not None and payload.resolve(dest).name==wanted['payload_id']:
            fingerprint=modular.checked_runtime(dest,wanted)
            if verification is not None: verification.update(wanted,runtime_sha256=fingerprint,tests_executed=0,native_probe_executed=False)
            return 'unchanged_modular'
        return 'modular_update'
    if seed is not None:
        modular.checked_runtime(seed,modular.identity(root,seed=seed))
        return 'modular_seed'
    if not force_modular and (setup_fast.verified(root) or prebuilt_bundle.verified_install(root)): return 'unchanged_classic'
    return 'modular_build'


def find_local_donor(root):
    """Offer a sibling ORBIT installation, never an arbitrary network/remote path.
    Caller must obtain explicit trust before importing it. No user data copied.
    """
    if os.path.lexists(root/modular.RUNTIME): return None
    try:
        candidates=[]
        for entry in root.parent.iterdir():
            if entry==root or not entry.name.casefold().startswith('orbit_v5.'):
                continue
            if not payload.plain(entry,True): continue
            folder=entry/modular.RUNTIME
            if not folder.exists() or not payload.plain(folder,True): continue
            candidates.append((folder.stat().st_mtime_ns,folder))
        for _,folder in sorted(candidates,key=lambda x:(-x[0],str(x[1])))[:20]:
            try:
                wanted=modular.identity(root,seed=folder)
                modular.checked_runtime(folder,wanted)
                return folder
            except (OSError,ValueError,TypeError,KeyError,AttributeError): continue
    except (OSError,ValueError): pass
    return None


def publish_mode(root, mode):
    if mode not in ('classic','modular'): raise ValueError('Mode invalide.')
    path=root/MODE_FILE
    if os.path.lexists(path) and not payload.plain(path): raise ValueError('Marqueur de lancement non ordinaire.')
    temp=None
    try:
        with tempfile.NamedTemporaryFile(dir=root,prefix='.launch-',delete=False) as f:
            temp=Path(f.name); f.write((mode+'\r\n').encode('ascii')); f.flush(); os.fsync(f.fileno())
        os.replace(temp,path)
    finally:
        if temp is not None: temp.unlink(missing_ok=True)


def save_report(root, report, evidence=None):
    atomic_json(root/REPORT,report)
    with tempfile.TemporaryDirectory(prefix='.setup-report-',dir=root) as tmp:
        out=Path(tmp)/'report.zip'
        with zipfile.ZipFile(out,'w',compression=zipfile.ZIP_DEFLATED) as z:
            from scripts.public_release.privacy_gate import check_report
            raw=(root/REPORT).read_bytes(); check_report(raw); z.writestr(REPORT,raw)
            if evidence is not None and evidence.exists() and payload.plain(evidence) and evidence.stat().st_size<=1024*1024:
                try:
                    raw=evidence.read_bytes(); check_report(raw); z.writestr(evidence.name,raw)
                except (OSError,ValueError,TypeError):
                    # Retain low-level diagnostic locally; do not export a potentially private value.
                    pass
            z.writestr('RESUME.txt','O.R.B.I.T. — préparation locale\nÉtat : '+report['status']+'\nLa préparation ne remplace pas la qualification ODK.\n')
            z.writestr('INSTRUCTIONS_IA.txt','Analysez SETUP_AUTO_REPORT.json et le rapport modulaire s’il est présent. Distinguez préparation et qualification ODK. Ne demandez ni identifiants, ni historique, ni journal brut.\n')
        os.replace(out,root/SHARE)


def tidy_reports(root, evidence):
    """Keep the share ZIP visible; archive technical reports without deleting evidence."""
    from scripts.odk_core.bundle import share_folder
    folder=share_folder(root)/'SETUP'
    folder.mkdir(exist_ok=True)
    if not payload.plain(folder,True): raise ValueError('Dossier diagnostics non ordinaire.')
    paths=[root/REPORT]
    if evidence==root/modular.REPORT:
        paths += [evidence,root/'MODULAR_LOCAL.log',root/'A_TRANSMETTRE_MODULAIRE.zip']
    for path in paths:
        if not os.path.lexists(path): continue
        target=folder/path.name
        if not payload.plain(path) or (os.path.lexists(target) and not payload.plain(target)):
            raise ValueError('Diagnostic non ordinaire.')
        os.replace(path,target)


def child(root, route, seed=None, trusted=False, install_only=False):
    if route=='precompiled': args=['prebuilt_bundle.py','install']
    elif route.startswith('classic'): args=['odk.py','--mode','setup']
    else:
        args=['setup_modular.py']
        if route=='modular_seed': args+=['--reuse-runtime',str(seed)]
        if trusted: args.append('--trusted-qualification')
        if install_only: args.append('--install-only')
    return subprocess.call([sys.executable,'-X','utf8',root/'scripts'/args[0],*args[1:]],cwd=root)


def evidence_stamp(path):
    try:
        if not payload.plain(path): return None
        stat=path.stat()
        return stat.st_mtime_ns,stat.st_size,stat.st_ino
    except OSError: return None


def run(root, *, classic=False, precompiled=False, seed=None, trusted=False, force_modular=False, recheck=False, runner=child, install_only=False, tidy=False):
    started=time.monotonic(); route='undecided'; status='ECHEC'; evidence=None; selection=0.; rc=1; operation=0.; candidate_report=None; before=None; verification={}
    # Own lock covers the routing/report lifecycle; lower-level scripts still hold their independent locks.
    with build_lock(root,filename='.orbit-setup-auto.lock'):
        try:
            with exclusive(root),build_lock(root):
                if os.path.lexists(root/MODE_FILE) and not payload.plain(root/MODE_FILE): raise ValueError('Marqueur de lancement non ordinaire.')
                route=choose(root,classic=classic,precompiled=precompiled,seed=seed,force_modular=force_modular or trusted,install_only=install_only,verification=verification)
                if recheck and route=='unchanged_modular': route='modular_update'
                if recheck and route=='unchanged_classic': route='classic'
                if trusted and route.startswith('modular') and modular.load_receipt(root/modular.EXPORT,modular.identity(root,seed=seed)) is None: raise ValueError('Qualification fournie absente ou incompatible.')
                selection=time.monotonic()-started
                print('SETUP : '+route,flush=True)
                if route.startswith('unchanged_'):
                    publish_mode(root,route.split('_',1)[1]); status='OK'; rc=0
            if not route.startswith('unchanged_'):
                # Refuse a clearly insufficient disk before staging. This is a conservative floor,
                # not an assurance of sufficient space for Qt/PyInstaller or future downloads.
                minimum=(1024 if route in ('modular_build','classic','classic_incompatible_runtime') else 256 if route in ('precompiled','modular_seed') else 64)*1024**2
                if shutil.disk_usage(root).free<minimum: raise OSError('Espace disque insuffisant pour le parcours choisi.')
                candidate_report=root/(modular.REPORT if route.startswith('modular') else ODK_REPORT) if route!='precompiled' else None
                before=evidence_stamp(candidate_report) if candidate_report is not None else None
                op_started=time.monotonic()
                try: rc=runner(root,route,seed,trusted,install_only=True) if install_only else runner(root,route,seed,trusted)
                finally: operation=time.monotonic()-op_started
                if candidate_report is not None and evidence_stamp(candidate_report) not in (None,before): evidence=candidate_report
                if rc==0:
                    with exclusive(root),build_lock(root):
                        # Recheck the receipt of a successful child before selecting its launcher.
                        if route.startswith('modular'):
                            wanted=modular.identity(root); dest=root/modular.RUNTIME
                            modular.checked_runtime(dest,wanted)
                            if (modular.load_install_receipt if install_only else modular.load_receipt)(dest/modular.RECEIPT,wanted) is None or payload.resolve(dest).name!=wanted['payload_id']:
                                raise ValueError('Qualification modulaire exacte absente.')
                            publish_mode(root,'modular')
                        elif route=='precompiled':
                            # Explicit trusted local archive, validated and probed by the child.
                            if not prebuilt_bundle.verified_install(root): raise ValueError('Preuve du déploiement précompilé absente ou invalide.')
                            publish_mode(root,'classic')
                        else:
                            if not setup_fast.verified(root): raise ValueError('Qualification classique exacte absente.')
                            publish_mode(root,'classic')
                        status='OK'
                else:
                    # No fallback after an actual failure; do not hide a regression.
                    status='PARTIEL' if rc==2 else 'ECHEC'
        except (OSError,ValueError,RuntimeError,TypeError,KeyError,AttributeError,subprocess.SubprocessError) as exc:
            print('SETUP refusé : '+str(exc),flush=True); status='ECHEC'; rc=1
        except KeyboardInterrupt:
            status='ANNULE'; rc=1
        # The optional GUI launcher never replaces an existing classic executable.
        if status=='OK' and 'modular' in route and os.name=='nt':
            import platform
            if platform.machine().lower() in ('amd64','x86_64'):
                try:
                    print('Lanceur ORBIT.exe : '+native_launcher.install(root),flush=True)
                except (OSError,ValueError) as exc:
                    print('Lanceur non installé ; LANCER.bat reste disponible : '+str(exc),flush=True)
        report={'format':1,'run_id':str(uuid.uuid4()),'odk_version':VERSION,'route':route,'status':status,'exit_code':rc,
                'selection_s':round(selection,3),'operation_s':round(operation,3),'elapsed_s':round(time.monotonic()-started,3),
                'finished':True,'installation_only':install_only,'new_qualification':False if install_only or route.startswith('unchanged_') or route=='precompiled' else None}
        if route=='unchanged_modular' and status=='OK': report['verified_installation']=verification
        # Keep older low-level evidence intact. Never attach a stale low-level failure/success report.
        save_report(root,report,evidence)
        if tidy:
            try: tidy_reports(root,evidence)
            except (OSError,ValueError) as exc: print("Rangement des diagnostics impossible (rapport conservé) : "+str(exc),flush=True)
        share_display=SHARE
        if tidy:
            try:
                from scripts.odk_core.bundle import share_folder, SHARE as UNIFIED_SHARE, ordinary
                target=share_folder(root)/UNIFIED_SHARE
                if os.path.lexists(target) and not ordinary(target): raise ValueError('Archive non ordinaire.')
                os.replace(root/SHARE,target)
                share_display='Rapport ODK/'+UNIFIED_SHARE
            except (OSError,ValueError) as exc: print('Regroupement impossible : '+str(exc),flush=True)
        print(f"SETUP {status} — {report['elapsed_s']:.2f} s. Rapport : {share_display}",flush=True)
        return rc


def main():
    p=argparse.ArgumentParser(description=__doc__)
    g=p.add_mutually_exclusive_group(); g.add_argument('--classic',action='store_true'); g.add_argument('--trusted-precompiled',action='store_true'); g.add_argument('--reuse-runtime',type=Path); g.add_argument('--modular',action='store_true'); g.add_argument('--export-runtime',action='store_true'); g.add_argument('--export-qualification',action='store_true')
    p.add_argument('--trusted-qualification',action='store_true',help='Réutilise une preuve modulaire exacte d’un producteur de confiance.')
    p.add_argument('--tidy',action='store_true',help='Range les diagnostics techniques dans Rapport ODK.')
    p.add_argument('--qualify',action='store_true',help='Qualification complète, séparée du SETUP courant.')
    p.add_argument('--fresh',action='store_true',help='Ne pas proposer un runtime voisin lors de la première installation.')
    p.add_argument('--recheck',action='store_true',help='Relance le contrôle natif du runtime inchangé (ou la qualification classique).')
    args=p.parse_args()
    if args.trusted_qualification and (args.classic or args.trusted_precompiled): p.error('Qualification modulaire incompatible avec ce mode.')
    if os.name!='nt' or sys.version_info<(3,11): print('Windows et Python 3.11+ requis pour SETUP.'); return 2
    if args.export_runtime or args.export_qualification:
        return subprocess.call([sys.executable,ROOT/'scripts'/'setup_modular.py','--export-runtime' if args.export_runtime else '--export-qualification'],cwd=ROOT)
    if args.trusted_precompiled or args.reuse_runtime or args.trusted_qualification: print('Utilisez exclusivement une archive ou un runtime local de confiance. SHA-256 ne constitue pas une signature.')
    seed=args.reuse_runtime.resolve() if args.reuse_runtime else None
    if not any((seed,args.fresh,args.classic,args.trusted_precompiled,args.qualify,args.trusted_qualification)) and sys.stdin.isatty():
        donor=find_local_donor(ROOT)
        if donor is not None:
            print('Runtime compatible trouvé : '+str(donor.parent),flush=True)
            try: answer=input('Réutiliser ce runtime local de confiance ? [o/N] ').strip().casefold()
            except EOFError: answer=''
            if answer in ('o','oui'): seed=donor
    try: return run(ROOT,classic=args.classic,precompiled=args.trusted_precompiled,seed=seed,trusted=args.trusted_qualification,force_modular=args.modular,recheck=args.recheck or args.qualify,install_only=not (args.qualify or args.classic or args.trusted_precompiled or args.trusted_qualification),tidy=args.tidy)
    except (OSError,RuntimeError,ValueError) as exc: print('SETUP refusé : '+str(exc)+' ; ne transmettez pas un ancien rapport.'); return 1

if __name__=='__main__': sys.exit(main())
