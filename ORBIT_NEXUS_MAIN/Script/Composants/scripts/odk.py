"""O.R.B.I.T. Developer Kit — orchestration and stable CLI."""
import argparse
import contextlib
import datetime as dt
import json
import os
import re
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

# Direct script and module execution share one package layout.
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.odk_core.config import *
from scripts.odk_core.report import (numeric_metrics, atomic_json, source_hash, harness_hash,
    file_hash, version_of_app, environment, normalize_output, parse_metrics, safe_evidence, previous_metrics, test_summary_ok, usable_baseline, gpu_permission_denied, read_comparison_reference, comparison_context)
from scripts.odk_core.process import exclusive, stop_child, execute
from scripts.odk_core.plan import plan
from scripts.odk_core.build_progress import ConsoleProgress, read_telemetry
from scripts.odk_core.setup_display import SetupDisplay
from scripts.odk_core.bundle import export_bundle, FOLDER, SHARE, invalidate_share, saved_kit
from scripts.odk_core.gui import gui as _gui

def runtime_difference(modular, payload, folder, expected):
    """Bounded diagnostic evidence: only previously verified native names leave the PC."""
    if not isinstance(expected, dict):
        return {'runtime_difference': 'baseline_unavailable'}
    try:
        observed = modular.native_inventory(folder)
    except (OSError, ValueError, TypeError, KeyError):
        observed = None
    missing, changed = [], []
    differences = {}
    for name, digest in sorted(expected.items()):
        # Never traverse an untrusted relative path or a reparse point.
        if not isinstance(name, str) or len(name)>240 or not re.fullmatch(r'[A-Za-z0-9_ .()+@/-]+', name):
            continue
        parts = name.split('/')
        if any(part in ('', '.', '..') for part in parts) or not (name == modular.EXE or parts[0] == '_internal'):
            continue
        if observed is not None:
            if name not in observed: missing.append(name)
            elif observed[name] != digest:
                changed.append(name)
                differences[name] = (digest, observed[name])
        else:
            try:
                if not payload.plain(folder, True): continue
                path = folder
                for part in parts[:-1]:
                    path = path/part
                    if not payload.plain(path, True): break
                else:
                    path = path/parts[-1]
                    if not payload.plain(path): missing.append(name)
                    else:
                        actual = file_hash(path)
                        if actual != digest:
                            changed.append(name)
                            differences[name] = (digest, actual)
            except (OSError, ValueError):
                continue
    evidence = {'runtime_difference': 'native_inventory_changed' if missing or changed else
                'native_inventory_invalid' if observed is None else 'metadata_or_payload_changed',
                'runtime_missing_count': len(missing), 'runtime_changed_count': len(changed)}
    if observed is not None:
        evidence['runtime_added_count'] = len(set(observed)-set(expected))
        if evidence['runtime_added_count']: evidence['runtime_difference'] = 'native_inventory_changed'
    if missing or changed:
        first = sorted(missing + changed)[0]
        evidence['runtime_first_differing_file'] = first
        # Only valid SHA-256 values for the same previously inventoried file.
        # Never disclose arbitrary strings or names of unexpected files.
        pair = differences.get(first)
        if pair and all(isinstance(value, str) and re.fullmatch(r'[0-9a-f]{64}', value) for value in pair):
            evidence['runtime_expected_sha256'], evidence['runtime_observed_sha256'] = pair
    return evidence


@contextlib.contextmanager
def diagnostic_workspace(result):
    """Finalize the report even if a temporary file remains locked."""
    directory = tempfile.TemporaryDirectory(prefix="odk-run-", ignore_cleanup_errors=True)
    try:
        yield directory.name
    finally:
        incomplete = False
        try:
            directory.cleanup()
        except OSError:
            incomplete = True
        result["temp_cleanup_incomplete"] = incomplete or os.path.lexists(directory.name)


def run(root=ROOT, mode='complet', *, validate_history=False, hours=1, cancel=None, notify=lambda *_:None, setup_panel=False):
    if hours not in (1,6,24,72): raise ValueError('Durée invalide')
    cancel=cancel or threading.Event(); root=Path(root).resolve()
    setup_started=time.monotonic()
    steps=plan(mode,validate_history,hours)
    with exclusive(root):
        # Invalidate the previous share before any new result can be mistaken for it.
        invalidate_share(root)
        if mode=='kit':
            # Never keep an old successful kit report after a new interrupted autotest.
            (root/KIT_REPORT).unlink(missing_ok=True)
        report_path=root/REPORT
        # Replace an older result immediately, so a failed run cannot appear as a fresh success.
        previous=root/PREVIOUS
        if report_path.is_file():
            # Keep the last complete report only, not a crash placeholder.
            try:
                old=json.loads(report_path.read_text(encoding='utf-8')) if report_path.stat().st_size<=1024*1024 else {}
                if old.get('finished') is True: os.replace(report_path,previous)
            except (OSError,ValueError,AttributeError): pass
        result={'odk_version':VERSION,'orbit_version':version_of_app(root),'run_id':str(uuid.uuid4()),'mode':mode,'finished':False,
                'started_utc':dt.datetime.now(dt.timezone.utc).isoformat(),'environment':environment(),
                'source_sha256':source_hash(root),'test_suite_sha256':harness_hash(root),'history_copy_requested':validate_history,'steps':[],
                'status':'EN_COURS','measurement_protocol':2,'test_target':TEST_TARGET,'test_target_advisory':True,'limits':['Les tests unitaires simulent Qt/Win32.','Les mesures synthétiques ne représentent pas une session réelle.','Aucun profil Chrome, Steam ou VLC réel n’est inspecté.','Le rendu et le journal réel restent à valider manuellement.','CPU/RAM : arbre du sous-processus de test, EXE uniquement pendant son autotest ; RSS cumulée, pages partagées possiblement comptées plusieurs fois ; échantillons manquants possibles ; CPU mesuré uniquement sur des intervalles où les mêmes identités de processus sont observées.','GPU/VRAM : sonde reportée, non exécutée dans les campagnes courantes.','La copie réelle, si autorisée, peut subsister après un arrêt brutal.']}
        atomic_json(report_path,result)
        venv=root/'.build-venv'/('Scripts/python.exe' if os.name=='nt' else 'bin/python')
        python=venv if venv.is_file() else Path(sys.executable)
        with diagnostic_workspace(result) as tmp:
            base=Path(tmp)
            for i,kind in enumerate(steps):
                notify(kind,'EN_COURS',i,len(steps)); work=base/kind; work.mkdir()
                env=dict(os.environ,PYTHONUTF8='1',PYTHONIOENCODING='utf-8',PYTHONUNBUFFERED='1')
                for name in ('APPDATA','LOCALAPPDATA','TEMP','TMP','TMPDIR'):
                    dest=work/name; dest.mkdir(); env[name]=str(dest)
                env['QT_QPA_PLATFORM']='offscreen'
                # Prevent a custom Python path from importing the user's application modules.
                env.pop('PYTHONPATH',None); env.pop('PYTHONHOME',None); env.pop('ORBIT_BUILD_PROGRESS',None)
                state='NON_EXECUTE'; code=None; elapsed=0.; metrics={}; reason=None; args=None; timeout=300; marker=None; raw=''; marker_text=''; progress=None
                script=lambda name:root/'scripts'/name
                if cancel.is_set(): state='ANNULE'; reason='Annulation demandée.'
                elif kind=='tests': args=[python,script('odk_tests.py')]; timeout=900
                elif kind=='odk_unit': args=[python,'-m','unittest','discover','-s','tests','-t','.','-p','test_odk*.py','-v']; timeout=300
                elif kind=='privacy': args=[python,'-m','unittest','-v','tests.test_chrome_sync','tests.test_chrome_paging','tests.test_details','tests.test_reference_sync','tests.test_p_plan','tests.test_audit_292']; timeout=600
                elif kind=='toolkit':
                    if os.name!='nt' and not os.environ.get('DISPLAY') and not os.environ.get('WAYLAND_DISPLAY'): reason='Affichage graphique indisponible.'
                    else: args=[python,script('odk_gui_check.py')]; timeout=30
                elif kind=='qt': marker=work/'selftest.txt'; args=[python,root/'app.py','--selftest',marker]; timeout=90
                elif kind=='native':
                    if os.name!='nt': reason='Windows requis.'
                    else:
                        probe=work/'probe'; probe.mkdir(); args=[python,script('odk_probe.py'),'native',probe]; timeout=120
                elif kind=='exe':
                    if os.name!='nt': reason='Windows requis.'
                    else:
                        from scripts.setup_auto import MODE_FILE
                        from scripts import setup_modular as modular
                        from scripts.rd_modulaire import payload
                        marker=work/'selftest.txt'
                        mode_path=root/MODE_FILE
                        try:
                            mode_value=mode_path.read_text(encoding='ascii').strip() if mode_path.is_file() else ('classic' if (root/'ORBIT.exe').is_file() else 'modular')
                            if mode_value=='modular':
                                dest=root/modular.RUNTIME
                                wanted=modular.identity(root)
                                runtime_fingerprint=modular.checked_runtime(dest,wanted)
                                runtime_record=payload.read_json(dest/payload.RUNTIME,2*1024*1024)
                                if payload.digest(payload.canonical(runtime_record))!=runtime_fingerprint:
                                    raise ValueError('Inventaire changé pendant la vérification.')
                                runtime_expected=runtime_record['native_files']
                                active=payload.resolve(dest)
                                if active.name!=wanted['payload_id'] or modular.load_install_receipt(dest/modular.RECEIPT,wanted) is None:
                                    raise ValueError('Payload non installé pour ces sources.')
                                args=[dest/modular.EXE,'--rd-payload',active.name,'--selftest',marker]; timeout=120
                                result['modular_runtime_sha256']=runtime_fingerprint
                                result['modular_exe_sha256']=file_hash(dest/modular.EXE)
                                result['modular_payload_id']=active.name
                                result['modular_install_matches_sources']=True
                            elif mode_value=='classic' and (root/'ORBIT.exe').is_file():
                                args=[root/'ORBIT.exe','--selftest',marker]; timeout=90
                            else: reason='EXE absent : lancer SETUP_EXE.'
                        except (OSError,ValueError,TypeError,KeyError):
                            reason='Runtime modulaire absent, incompatible ou non vérifié : lancer SETUP_EXE.'
                elif kind=='build':
                    if os.name!='nt': reason='Windows requis pour compiler.'
                    else:
                        args=[sys.executable,script('build_windows.py')]; timeout=1800
                        progress_file=work/'build-progress.json'
                        env['ORBIT_BUILD_PROGRESS']=str(progress_file)
                        progress=ConsoleProgress(progress_file, panel=SetupDisplay() if setup_panel else None, started=setup_started if setup_panel else None)
                elif kind=='copy':
                    if os.name!='nt': reason='Windows requis.'
                    elif not os.environ.get('LOCALAPPDATA'): reason='LOCALAPPDATA indisponible.'
                    else:
                        # Only this explicitly authorized child gets real LOCALAPPDATA, and takes the ORBIT lock.
                        env['LOCALAPPDATA']=os.environ['LOCALAPPDATA']; marker=work/'validation.txt'
                        args=[python,script('odk_validate.py'),marker]; timeout=600
                elif kind=='gpu':
                    powershell=Path(os.environ.get('SystemRoot','C:/Windows'))/'System32/WindowsPowerShell/v1.0/powershell.exe'
                    if os.name!='nt' or not powershell.is_file(): reason='Compteurs GPU Windows indisponibles.'
                    else: args=[powershell,'-NoProfile','-NonInteractive','-File',script('odk_gpu.ps1')]; timeout=60
                elif kind=='benchmark': args=[python,script('benchmark.py'),'--rows',str(1000000 if mode=='stress' else 100000)]; timeout=600
                elif kind=='soak': args=[python,script('soak.py'),'--seconds','86400']; timeout=600
                elif kind=='endurance':
                    seconds=hours*3600 if mode=='endurance' else 15
                    probe=work/'probe'; probe.mkdir(); args=[python,script('odk_probe.py'),'endurance',probe,'--seconds',str(seconds)]; timeout=seconds+60
                if args is not None:
                    try:
                        resources={}
                        try:
                            state,code,raw,elapsed=execute(args,root,env,timeout,cancel,defer_cancel=kind=='copy',metrics_out=resources if kind in ('qt','exe','benchmark','endurance') else None,progress=progress)
                        finally:
                            if progress is not None: progress.close()
                        raw=normalize_output(raw)
                        telemetry=(read_telemetry(progress_file) or {}) if kind=='build' else None
                        metrics=parse_metrics(kind,raw,build_telemetry=telemetry); metrics.update(resources)
                        marker_text=marker.read_text(encoding='utf-8',errors='replace') if marker is not None and marker.is_file() else ''
                        if kind=='qt' and state=='ECHEC' and "No module named 'PySide6'" in (raw+marker_text):
                            state='NON_EXECUTE'; reason='PySide6 absent : lancer SETUP_EXE.'
                        if kind=='toolkit' and state=='OK' and 'ODK_GUI_OK' not in raw: state='ECHEC'; reason='Autotest Tk absent.'
                        if kind=='native' and state=='ECHEC' and 'ModuleNotFoundError' in raw: reason='Dépendance native indisponible : lancer SETUP_EXE.'
                        if state=='OK' and kind in ('qt','exe','copy'):
                            expected='RÉSULTAT : OK' if kind=='copy' else 'Autotest terminé : code 0'
                            if not marker.is_file() or expected not in marker_text:
                                state='ECHEC'; reason='Rapport positif absent.'
                            elif kind=='copy':
                                match=re.search(r'Version initiale : (\d+) ; traces : (\d+) ; intervalles : (\d+)\.',marker_text)
                                if match: metrics=dict(zip(('schema','traces','intervals'),map(int,match.groups())))
                        if kind in ('tests','privacy','odk_unit') and state=='OK' and (not metrics.get('tests') or not test_summary_ok(raw)):
                            state='ECHEC'; reason='Résumé positif des tests absent.'
                        if kind in ('tests','privacy','odk_unit') and state=='OK' and (metrics.get('failures',0) or metrics.get('errors',0) or metrics.get('skipped',0)>metrics.get('tests',0)):
                            state='ECHEC'; reason='Résumé des tests contradictoire.'
                        if kind in ('tests','privacy','odk_unit') and state=='OK' and (metrics.get('skipped',0) or metrics.get('expected_failures',0)):
                            state='NON_EXECUTE'; reason='Tests ignorés ou échecs attendus ; qualification partielle.'
                        if kind=='gpu' and state=='ECHEC' and gpu_permission_denied(raw):
                            state='NON_EXECUTE'; reason='Accès aux compteurs ou exécution PowerShell refusés ; aucune modification de la politique de sécurité.'
                        if kind=='gpu' and state=='OK' and (not metrics.get('gpu_samples') or 'gpu_engine_peak_pct' not in metrics or 'gpu_adapter_dedicated_peak_mib' not in metrics):
                            state='NON_EXECUTE'; reason='Compteurs GPU ou VRAM incomplets ou indisponibles.'
                        if kind=='benchmark' and state=='OK' and (metrics.get('rows')!=(1000000 if mode=='stress' else 100000) or "Intégrité : [('ok',)]" not in raw):
                            state='ECHEC'; reason='Intégrité ou mesures absentes.'
                        if kind=='soak' and state=='OK' and (metrics.get('seconds')!=86400 or 'integrity: True' not in raw or metrics.get('duration')!=metrics.get('expected')):
                            state='ECHEC'; reason='Invariant d’endurance absent.'
                        if kind=='endurance' and state=='OK' and (metrics.get('wall_seconds',0)<seconds or not metrics.get('samples')):
                            state='ECHEC'; reason='Mesures d’endurance absentes.'
                        if kind=='endurance' and mode=='endurance' and state=='OK' and (metrics.get('observation_coverage_pct',0)<95 or metrics.get('max_sample_gap_s',1e9)>10):
                            state='NON_EXECUTE'; reason='Endurance discontinue : veille, suspension ou échantillons manquants.'
                        if kind=='native' and state=='OK' and (metrics.get('native_window')!=1 or metrics.get('shortcut_import')!=1 or metrics.get('com_lane_probe')!=1):
                            state='ECHEC'; reason='Preuves Win32/COM absentes.'
                        if kind=='native' and state=='OK' and (metrics.get('jump_list_probe')!=1 or metrics.get('volume_fixture_probe')!=1):
                            state='ECHEC'; reason='Preuves de lecture OLE ou du volume local absentes.'
                        if kind=='native' and state=='OK' and metrics.get('process_identity_probe')!=1:
                            state='ECHEC'; reason='Preuve d’identité de processus absente.'
                        if kind=='native' and state=='OK' and metrics.get('session_observable_probe')!=1:
                            state='NON_EXECUTE'; reason='Session interactive non observable ou accès indisponible.'
                        if kind=='native' and state=='OK' and (metrics.get('wal_probe')!=1 or metrics.get('junction_probe')!=1):
                            state='NON_EXECUTE'; reason='WAL ou jonction native non qualifié sur ce stockage.'
                        if kind=='build' and state=='OK':
                            candidate=root/'ORBIT.exe'; log=root/'BUILD_LOG.txt'
                            # Read only the current build's final log segment; do not export it.
                            build_tail=''
                            if log.is_file():
                                with log.open('rb') as f:
                                    f.seek(0,os.SEEK_END); f.seek(max(0,f.tell()-1024*1024))
                                    build_tail=normalize_output(f.read().decode('utf-8',errors='replace'))
                            sha=re.search(r'^SHA-256 : ([0-9a-f]{64})$',build_tail,re.M)
                            if ('REUSSITE :' not in raw or not candidate.is_file() or not sha
                                or 'Autotest EXE : code 0' not in build_tail or sha[1]!=file_hash(candidate)):
                                state='ECHEC'; reason='Publication ou empreinte de l’EXE non confirmée.'
                            else:
                                metrics=parse_metrics('build',raw,build_telemetry=telemetry); metrics['exe_bytes']=candidate.stat().st_size
                    except Exception: state='ECHEC'; reason='Erreur d’orchestration ou de lecture du rapport.'
                if state=='ECHEC' and reason is None: reason='Le sous-processus a signalé un échec.'
                # Fixed labels and numeric metrics only; never raw stderr, paths, exception text or SQL.
                step={'id':kind,'label':LABELS[kind],'status':state,'exit_code':code,'elapsed_s':elapsed,'metrics':numeric_metrics(metrics),'reason':reason,'evidence':safe_evidence(kind,raw+'\n'+marker_text) if state!='OK' else {}}
                if kind=='tests' and code==0 and state=='NON_EXECUTE':
                    step['evidence']={k:v for k,v in step['evidence'].items() if k=='skipped_tests'}
                result['steps'].append(step); atomic_json(report_path,result); notify(kind,state,i+1,len(steps))
        if (root/'ORBIT.exe').is_file() and not result.get('modular_install_matches_sources'):
            try: result['exe_sha256']=file_hash(root/'ORBIT.exe')
            except OSError: result['exe_sha256']=None
        if result.get('modular_install_matches_sources'):
            try:
                current=modular.identity(root)
                runtime_dir=root/modular.RUNTIME
                valid=(current['payload_id']==result['modular_payload_id']
                       and payload.resolve(runtime_dir).name==result['modular_payload_id']
                       and modular.checked_runtime(runtime_dir,current)==result['modular_runtime_sha256']
                       and file_hash(runtime_dir/modular.EXE)==result['modular_exe_sha256'])
                result['modular_runtime_unchanged_during_run']=valid
            except (OSError,ValueError,TypeError,KeyError):
                result['modular_runtime_unchanged_during_run']=False
            if not result['modular_runtime_unchanged_during_run']:
                result['modular_install_matches_sources']=False
                for step in result['steps']:
                    if step['id']=='exe' and step['status']=='OK':
                        step.update(status='ECHEC',reason='Runtime modifié pendant le diagnostic.')
                        step['evidence'].update(runtime_difference(modular,payload,root/modular.RUNTIME,runtime_expected))
        result['source_unchanged_during_run']=source_hash(root)==result['source_sha256'] and harness_hash(root)==result['test_suite_sha256']
        statuses={s['status'] for s in result['steps']}
        result['status']='ECHEC' if statuses & {'ECHEC','DELAI_DEPASSE'} or not result['source_unchanged_during_run'] else 'ANNULE' if 'ANNULE' in statuses or cancel.is_set() else 'PARTIEL' if 'NON_EXECUTE' in statuses else 'OK'
        test_step=next((x for x in result['steps'] if x['id']=='tests'),None)
        if test_step:
            m=test_step['metrics']
            count=m.get('tests',0); skipped=m.get('skipped',0); expected=m.get('expected_failures',0)
            # In a failed/interrupted run, unittest failures can include subtests;
            # an exact number of successful individual tests cannot be inferred.
            passed=count-skipped-expected if test_step['status'] in ('OK','NON_EXECUTE') and count else None
            result['test_progress']={'discovered':count,'passed':passed,'skipped':skipped,'expected_failures':expected,
                'failed':m.get('failures',0)+m.get('errors',0)+m.get('unexpected_successes',0),
                'target':TEST_TARGET,'target_advisory':True,'target_reached':passed is not None and passed>=TEST_TARGET}
        result['finished']=True; result['ended_utc']=dt.datetime.now(dt.timezone.utc).isoformat()
        if mode=='setup' and result['status']=='OK' and result.get('exe_sha256'):
            atomic_json(root/BUILD_ID,{'source_sha256':result['source_sha256'],'exe_sha256':result['exe_sha256']})
        result['exe_matches_last_setup']=None
        if result.get('exe_sha256') and (root/BUILD_ID).is_file():
            try:
                manifest=json.loads((root/BUILD_ID).read_text(encoding='utf-8'))
                result['exe_matches_last_setup']=(manifest=={'source_sha256':result['source_sha256'],'exe_sha256':result['exe_sha256']})
            except (OSError,ValueError): pass
        if any(step['id']=='exe' and step['status']=='OK' for step in result['steps']) and result['exe_matches_last_setup'] is not True and not (result.get('modular_install_matches_sources') and result['source_unchanged_during_run']):
            if result['status']=='OK': result['status']='PARTIEL'
            result['qualification_note']='EXE autotesté, mais sa correspondance aux sources du dernier SETUP n’est pas établie.'
        if result.get('temp_cleanup_incomplete'):
            # Keep genuine step outcomes; cleanup is a separate qualification warning.
            if result['status']=='OK': result['status']='PARTIEL'
            result['cleanup_note']='Des fichiers temporaires du diagnostic peuvent subsister localement.'
        old=read_comparison_reference(root/BASELINE) if mode in ('complet','regression') else None
        result['comparison'],result['comparison_status']=comparison_context(old,result)
        # Preserve the last independent kit outcome even across other modes.
        # It is never attached to a different source/harness revision.
        if mode=='kit':
            proof=saved_kit(root,result)
            if proof is not None: atomic_json(root/KIT_REPORT,proof)
        result['kit_report_available']=saved_kit(root,result) is not None
        if mode in ('complet','regression') and usable_baseline(result):
            # Keep a complete baseline when a later partial run loses its successful probes.
            keep_old=False
            try:
                old=read_comparison_reference(root/BASELINE)
                keep_old=(usable_baseline(old) and old.get('measurement_protocol')==2 and old.get('environment')==result['environment'] and
                          {x['id'] for x in old['steps'] if x['status']=='OK'} - {x['id'] for x in result['steps'] if x['status']=='OK'})
            except (OSError,ValueError,TypeError,KeyError,AttributeError): pass
            if not keep_old: atomic_json(root/BASELINE,result)
        result["report_bundle_ready"] = True
        # Preserve the build evidence independently of subsequent diagnostics.
        # A failed new setup must not replace the last successful one.
        try:
            export_bundle(root, result)
        except (OSError, ValueError, TypeError):
            result["report_bundle_ready"] = False
        if mode=='setup' and result['status']=='OK' and result['exe_matches_last_setup'] is True and result['report_bundle_ready']:
            atomic_json(root/SETUP_REPORT,result)
        atomic_json(report_path,result)
        return result


def gui(*, root=ROOT, runner=run, test_hook=None):
    return _gui(root=root, runner=runner, test_hook=test_hook)


def main():
    p=argparse.ArgumentParser(description='O.R.B.I.T. Developer Kit'); p.add_argument('--version',action='version',version='ODK '+VERSION); p.add_argument('--mode',choices=MODES); p.add_argument('--validate-history',action='store_true'); p.add_argument('--hours',type=int,choices=[1,6,24,72],default=1)
    args=p.parse_args()
    if sys.version_info < (3,11): print('Python 3.11+ requis.'); return 2
    if args.mode is None:
        try: return gui()
        except (ImportError,RuntimeError): print('Interface indisponible. Utilisez --mode complet.'); return 2
        except Exception: print('Interface indisponible. Utilisez --mode complet.'); return 2
    try:
        started=time.monotonic()
        r=run(mode=args.mode,validate_history=args.validate_history,hours=args.hours,setup_panel=args.mode=='setup',notify=lambda k,s,n,t:print(f'[{n}/{t}] {LABELS[k]} : {s}',flush=True))
        print('Résultat :',r['status'],'—',REPORT)
        if args.mode=='setup':
            step=next((x for x in r['steps'] if x['id']=='build'),None)
            if step is not None:
                from scripts.odk_core.build_progress import STAGES
                keys=('build_env_s','build_deps_s','build_tests_s','build_source_probe_s','build_pack_s','build_exe_probe_s','build_publish_s')
                for name,key in zip(STAGES,keys):
                    if key in step['metrics']: print(f"  {name} : {step['metrics'][key]:.2f} s")
                print(f"Build : {step['elapsed_s']:.2f} s ; SETUP avec rapport ODK : {time.monotonic()-started:.2f} s (hors pause).")
        if r.get('temp_cleanup_incomplete'): print(r['cleanup_note'])
        print('Archive a transmettre : '+FOLDER+'/'+SHARE if r.get('report_bundle_ready') else 'Dossier partageable indisponible ; rapport principal conservé.')
        return 0 if r['status']=='OK' else 2 if r['status']=='PARTIEL' else 1
    except Exception: print('Diagnostic interrompu : dossier inaccessible, verrou actif ou erreur interne. Ne pas transmettre un ancien rapport.'); return 1

if __name__=='__main__': sys.exit(main())
