"""Build/measure a disposable Windows onedir runtime; never replaces ORBIT.exe."""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path: sys.path.insert(0,str(ROOT))
from scripts.rd_modulaire import payload
from scripts import setup_cache
from scripts.build_windows import build_lock,run_stage,is_windows_executable
from scripts.odk_core.process import exclusive


def recipe_id():
    folder=ROOT/'scripts'/'rd_modulaire'
    h=hashlib.sha256()
    for name in ('payload.py','bootstrap.py','runtime.spec','build_runtime.py'):
        h.update(name.encode()); h.update(b'\0'); h.update((folder/name).read_bytes()); h.update(b'\0')
    return h.hexdigest()


def test(portable,payload_id,path):
    exe=portable/'ORBIT-RD.exe'
    if not is_windows_executable(exe): raise RuntimeError('Runtime PE absent.')
    with tempfile.TemporaryDirectory(prefix='orbit-rd-probe-') as tmp:
        report=Path(tmp)/'selftest.txt'
        result=subprocess.run([str(exe),'--rd-payload',payload_id,'--selftest',str(report)],cwd=portable,timeout=120)
        if result.returncode or not report.is_file() or 'Autotest terminé : code 0' not in report.read_text(encoding='utf-8'):
            raise RuntimeError('Autotest runtime R&D échoué.')


def main():
    parser=argparse.ArgumentParser(description=__doc__); parser.add_argument('--update',action='store_true'); args=parser.parse_args()
    if os.name!='nt': print('NON_EXECUTE : Windows requis.'); return 2
    dest=ROOT/'RD_RUNTIME'; start=time.monotonic()
    try:
        with exclusive(ROOT),build_lock(ROOT):
            if args.update:
                if not payload.plain(dest,True): raise RuntimeError('Runtime R&D non ordinaire.')
                if payload.read_json(dest/payload.RUNTIME,4096).get('recipe_sha256')!=recipe_id(): raise RuntimeError('Recette modifiée : nouveau runtime nécessaire.')
                payload.update(ROOT,dest,lambda pid,path:test(dest,pid,path))
            else:
                if dest.exists(): raise RuntimeError('RD_RUNTIME existe ; utilisez --update ou un dossier source neuf.')
                python=ROOT/'.build-venv'/'Scripts'/'python.exe'
                if not setup_cache.matches(setup_cache.pins(ROOT),setup_cache.inventory(python,ROOT)): raise RuntimeError('Environnement de compilation existant non conforme.')
                contract=payload.manifest_for(payload.read_files(ROOT,source=True))['dependency_contract']; recipe=recipe_id()
                with tempfile.TemporaryDirectory(prefix='.orbit-rd-runtime-',dir=ROOT) as temp:
                    work=Path(temp); spec=ROOT/'scripts'/'rd_modulaire'/'runtime.spec'
                    with (ROOT/'RD_RUNTIME_LOCAL.log').open('w',encoding='utf-8') as log:
                        run_stage('Runtime stable R&D',[python,'-m','PyInstaller','--noconfirm','--workpath',work/'work','--distpath',work/'dist',spec],log,ROOT,extra_env={'PYINSTALLER_CONFIG_DIR':str(work/'cache')})
                    candidate=work/'dist'/'ORBIT-RD'
                    if contract!=payload.manifest_for(payload.read_files(ROOT,source=True))['dependency_contract'] or recipe!=recipe_id(): raise RuntimeError('Contrat ou recette modifié pendant le build.')
                    (candidate/payload.RUNTIME).write_bytes(payload.canonical({'format':1,'dependency_contract':contract,'recipe_sha256':recipe}))
                    payload.update(ROOT,candidate,lambda pid,path:test(candidate,pid,path))
                    os.rename(candidate,dest)
        print(json.dumps({'elapsed_s':round(time.monotonic()-start,3),'mode':'update' if args.update else 'runtime_build','status':'OK'})); return 0
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as exc: print(f'R&D refusée : {exc}'); return 1

if __name__=='__main__': sys.exit(main())
