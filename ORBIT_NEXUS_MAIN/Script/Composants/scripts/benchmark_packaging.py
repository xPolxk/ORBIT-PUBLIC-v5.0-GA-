"""Compare native Windows packaging modes in an isolated source copy.
No publication, no existing EXE/cache changes, no dependency installation.
Run from an existing, qualified build environment. Results are experimental.
"""
import argparse
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path: sys.path.insert(0,str(ROOT))
from scripts import setup_cache
from scripts.build_windows import build_lock,run_stage,run_selftest,is_windows_executable
from scripts.odk_core.process import exclusive
from scripts.odk_core.report import atomic_json
from scripts.odk_core.bundle import ordinary


def command(python,root,workspace,mode,dist):
    icon=root/'orbit'/'assets'/'orbit.ico'
    if mode not in ('onefile','onedir'): raise ValueError('Mode inconnu.')
    return [python,'-m','PyInstaller','--noconfirm','--noupx','--'+mode,'--windowed','--name','ORBIT','--icon',icon,
            '--add-data',f'{icon.parent}{os.pathsep}orbit/assets','--specpath',workspace/'spec',
            '--workpath',workspace/'work','--distpath',dist,'--hidden-import=win32gui',
            '--hidden-import=win32process','--hidden-import=win32evtlog','--hidden-import=win32timezone',
            '--hidden-import=win32com.client','--hidden-import=pythoncom','--hidden-import=pywintypes',
            '--collect-submodules','win32com',root/'app.py']


def trial(python,root,workspace,mode,phase,log):
    dist=workspace/('dist-'+phase)
    t=time.monotonic()
    run_stage('Packaging '+mode+' '+phase,command(python,root,workspace,mode,dist),log,root,
              extra_env={'PYINSTALLER_CONFIG_DIR':str(workspace/'cache')})
    pack=round(time.monotonic()-t,3)
    exe=dist/'ORBIT.exe' if mode=='onefile' else dist/'ORBIT'/'ORBIT.exe'
    if not is_windows_executable(exe): raise RuntimeError('Candidat PE absent.')
    size=sum(p.stat().st_size for p in dist.rglob('*') if p.is_file())
    t=time.monotonic(); run_selftest(exe,log)
    return {'mode':mode,'phase':phase,'pack_s':pack,'probe_s':round(time.monotonic()-t,3),'bytes':size,'status':'OK'}


def benchmark(root,python,output,*,modes=('onefile','onedir')):
    info=setup_cache.inventory(python,root)
    if not setup_cache.matches(setup_cache.pins(root),info): raise RuntimeError('Environnement existant non conforme ; benchmark refusé.')
    base=root/'.build'; base.mkdir(exist_ok=True)
    if not ordinary(base,directory=True): raise RuntimeError('Dossier .build non ordinaire.')
    report={'platform':'Windows','scope':'packaging et autotest seulement, sans publication ni qualification complète','trials':[]}
    # Fresh temporary directory, distinct modes and fresh dist for each trial.
    with tempfile.TemporaryDirectory(prefix='rd-pack-',dir=base) as temp:
        temp=Path(temp)
        with (root/'RD_PACKAGING_LOCAL.log').open('w',encoding='utf-8') as log:
            for mode in modes:
                workspace=temp/mode; workspace.mkdir(); clone=workspace/'source'; clone.mkdir()
                for name in ('spec','work','cache'): (workspace/name).mkdir()
                shutil.copy2(root/'app.py',clone/'app.py'); shutil.copytree(root/'orbit',clone/'orbit',ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
                for phase in ('cold','warm','source_change'):
                    if phase=='source_change':
                        with (clone/'app.py').open('a',encoding='utf-8') as f: f.write('\n# RD: modification source sans changement fonctionnel.\n')
                    try: result=trial(python,clone,workspace,mode,phase,log)
                    except Exception as exc:
                        # Keep private diagnostics local; shared output is numeric/status only.
                        log.write(f'{type(exc).__name__}: {exc}\n'); log.flush()
                        result={'mode':mode,'phase':phase,'status':'ECHEC'}
                    report['trials'].append(result); atomic_json(output,report)
    return report


def main():
    parser=argparse.ArgumentParser(description=__doc__); parser.add_argument('--mode',choices=['both','onefile','onedir'],default='both'); args=parser.parse_args()
    if os.name!='nt': print('NON_EXECUTE : Windows requis.'); return 2
    try:
        with exclusive(ROOT),build_lock(ROOT):
            result=benchmark(ROOT,ROOT/'.build-venv'/'Scripts'/'python.exe',ROOT/'RD_PACKAGING.json',modes=('onefile','onedir') if args.mode=='both' else (args.mode,))
        print(json.dumps(result,ensure_ascii=False,indent=2)); return 0 if all(x['status']=='OK' for x in result['trials']) else 1
    except (OSError,ValueError,RuntimeError) as exc: print(f'Benchmark refusé : {exc}'); return 1

if __name__=='__main__': sys.exit(main())
