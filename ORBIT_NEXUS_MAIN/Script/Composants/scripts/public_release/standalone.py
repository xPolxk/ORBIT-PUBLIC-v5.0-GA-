"""Windows-only producer. Create an offline candidate from a clean CPython x64 installation.
No user history, installed venv, local receipts or diagnostic logs are shipped.
Run in a disposable Windows build VM, not on the receiving computer.
"""
import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path: sys.path.insert(0,str(ROOT))
from scripts.public_release.layout import MANIFEST, create_destination, inventory, ordinary, digest, publish_launcher
from scripts.public_release.setup_gui import backend_env, setup_args
from scripts.public_release.pack import archive
from scripts import setup_cache, setup_modular as modular
from scripts.rd_modulaire import payload

# Copy only a clean *base* interpreter, never an installed virtualenv or user packages.
ROOT_FILE=re.compile(r'(?:pythonw?\.exe|python\d*\.dll|vcruntime\d+(?:_\d+)?\.dll|LICENSE\.txt|NEWS\.txt)',re.I)
EXCLUDED={'site-packages','__pycache__','test','tests','idlelib','sitecustomize.py','usercustomize.py','.env'}

def copy_python(home, dest):
    home=Path(home); dest=Path(dest)
    if not ordinary(home,True) or (home/'pyvenv.cfg').exists(): raise ValueError('CPython de base requis, pas un venv.')
    dest.mkdir()
    for p in home.iterdir():
        if ROOT_FILE.fullmatch(p.name):
            if not ordinary(p): raise ValueError('Fichier Python non ordinaire.')
            shutil.copyfile(p,dest/p.name)
    for folder in ('DLLs','Lib','tcl'):
        src=home/folder
        if not ordinary(src,True): raise ValueError('Distribution CPython complète avec Tcl/Tk requise.')
        for base,dirs,files in os.walk(src,followlinks=False):
            base=Path(base)
            dirs[:]=[d for d in dirs if d.casefold() not in EXCLUDED]
            for d in dirs:
                if not ordinary(base/d,True): raise ValueError('Lien dans la distribution Python.')
            for name in files:
                p=base/name
                if name.casefold() in EXCLUDED or p.suffix.lower() in ('.pyc','.pyo','.pth','.log','.db','.sqlite','.sqlite3','.pfx'): continue
                if not ordinary(p): raise ValueError('Fichier Python non ordinaire.')
                target=dest/p.relative_to(home);target.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(p,target)
    for name in ('python.exe','pythonw.exe','LICENSE.txt','DLLs/_tkinter.pyd','Lib/tkinter/__init__.py','Lib/venv/__init__.py','Lib/ensurepip/__init__.py'):
        if not (dest/name).is_file(): raise ValueError('Composant CPython manquant : '+name)
    if not list((dest/'Lib/ensurepip/_bundled').glob('pip-*.whl')): raise ValueError('ensurepip incomplet.')
    return dest

def clean_env(public, sandbox=None):
    env=backend_env(public)
    # Never use external Python package paths/configuration; do not copy credentials.
    env['PYTHONNOUSERSITE']='1'
    if sandbox:
        for name in ('LOCALAPPDATA','APPDATA','TEMP','TMP','TMPDIR'):
            path=sandbox/name;path.mkdir(parents=True,exist_ok=True);env[name]=str(path)
    return env

def run(args, cwd, env, timeout=3600):
    print('Contrôle : '+Path(args[0]).name,flush=True)
    subprocess.run([str(x) for x in args],cwd=cwd,env=env,check=True,timeout=timeout)

def append_inventory(public, original, prefixes):
    # Only existing verified public entries plus producer-owned explicit component trees.
    files=dict(original)
    for prefix in prefixes:
        folder=public/prefix
        for base,dirs,names in os.walk(folder,followlinks=False):
            base=Path(base)
            if not ordinary(base,True) or any(not ordinary(base/d,True) for d in dirs): raise ValueError('Lien dans un composant autonome.')
            for name in names:
                p=base/name
                if not ordinary(p): raise ValueError('Fichier autonome non ordinaire.')
                rel=p.relative_to(public).as_posix()
                if rel in files: raise ValueError('Entrée autonome dupliquée.')
                files[rel]={'bytes':p.stat().st_size,'sha256':digest(p)}
    (public/MANIFEST).write_text(json.dumps({'format':1,'candidate':'PUBLIC-BIS.3-AUTONOME','files':files},ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    inventory(public)

def export_seed(root,dest):
    wanted=modular.identity(root); runtime=root/modular.RUNTIME
    fingerprint=modular.checked_runtime(runtime,wanted)
    if modular.load_receipt(runtime/modular.RECEIPT,wanted) is None or payload.resolve(runtime).name!=wanted['payload_id']:
        raise ValueError('Compilation producteur non qualifiée.')
    files=modular.native_inventory(runtime);dest.mkdir()
    for name in files:
        target=dest/name;target.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(runtime/name,target)
    shutil.copyfile(runtime/payload.RUNTIME,dest/payload.RUNTIME)
    if modular.checked_runtime(dest,wanted)!=fingerprint: raise ValueError('Copie du runtime altérée.')

def build(public, python_home, output):
    if os.name!='nt' or platform.machine().lower() not in ('amd64','x86_64') or sys.maxsize<=2**32 or sys.version_info<(3,11): raise RuntimeError('Producteur Windows x64, CPython 3.11+ requis.')
    public=Path(public).absolute();output=Path(output).absolute()
    if output.suffix.lower()!='.zip' or output.exists() or public.resolve() in output.resolve().parents: raise ValueError('Choisissez un nouveau ZIP hors du dossier source.')
    original=inventory(public)
    if any(n.startswith(('Script/Python/','Script/Wheels/','Script/RuntimeSeed/')) for n in original): raise ValueError('Partez du paquet source, pas du paquet autonome.')
    with tempfile.TemporaryDirectory(prefix='orbit-public-producer-') as tmp:
        base=Path(tmp); candidate=create_destination(public,base/'ORBIT_PUBLIC_AUTONOME')
        home=copy_python(python_home,candidate/'Script/Python'); python=home/'python.exe'
        env=clean_env(candidate,base/'sandbox')
        run([python,'-I','-B','-c',f'import sys,struct,tkinter,venv,ensurepip; assert struct.calcsize("P")==8 and tuple(sys.version_info[:3]) == {tuple(sys.version_info[:3])!r}; t=tkinter.Tk(); t.withdraw(); t.destroy()'],candidate,env,120)
        # Download exactly the direct pins plus their resolved wheels on the producer.
        # Receiver has no index access and no source distributions to build.
        wheels=candidate/'Script/Wheels';wheels.mkdir()
        pins=setup_cache.runtime_pins(setup_cache.pins(candidate/'Script/Composants'))
        if not pins: raise ValueError('Contrat de dépendances non épinglé.')
        fetch_env=clean_env(candidate,base/'sandbox')
        fetch_env.pop('PIP_NO_INDEX',None);fetch_env.pop('PIP_FIND_LINKS',None)
        run([sys.executable,'-I','-m','pip','download','--disable-pip-version-check','--no-cache-dir','--index-url','https://pypi.org/simple','--only-binary=:all:','--dest',wheels,*[f'{k}=={v}' for k,v in sorted(pins.items())]],candidate,fetch_env)
        if not list(wheels.iterdir()) or any(p.suffix!='.whl' or not ordinary(p) for p in wheels.iterdir()): raise ValueError('Dépendances hors ligne incomplètes.')
        append_inventory(candidate,original,('Script/Python','Script/Wheels'))
        # Build and fully qualify the exact sources on a separate, offline-configured copy.
        producer=create_destination(candidate,base/'producer'); root=producer/'Script/Composants'
        run([producer/'Script/Python/python.exe','-X','utf8',root/'scripts/setup_auto.py','--fresh','--modular','--qualify','--tidy'],root,clean_env(producer,base/'sandbox'))
        export_seed(root,candidate/'Script/RuntimeSeed')
        # Explicitly describe the distinction between the producing machine and clean Windows validation.
        note=candidate/'Read me'/'Bienvenue.txt'
        note.write_text('O.R.B.I.T. — candidat autonome Windows x64\n\nExtraire le ZIP entier, puis double-cliquer sur Setup.exe. Le Python, les roues de dépendances et le runtime natif sont inclus. Aucune installation de Python système n’est attendue. Le SETUP importe le runtime vérifié et effectue son propre test de démarrage.\n\nL’ODK utilise le Python inclus et les dépendances hors ligne. Les tests de production ne remplacent pas la qualification sur une machine Windows propre, sans Python système ni réseau. Les lanceurs ne sont pas signés : ne désactivez pas les protections Windows.\n\nPour les données et le retrait, voir Docs/Confidentialite.txt et la recette de qualification. Les données existantes sont conservées.\n',encoding='utf-8-sig')
        original['Read me/Bienvenue.txt']={'bytes':note.stat().st_size,'sha256':digest(note)}
        append_inventory(candidate,original,('Script/Python','Script/Wheels','Script/RuntimeSeed'))
        # Fresh receiver copy, with no build venv or active runtime from the producer.
        receiver=create_destination(candidate,base/'receiver');root=receiver/'Script/Composants';env=clean_env(receiver,base/'receiver-sandbox')
        run([receiver/'Setup.exe','--selftest-ui'],root,env,120)
        run(setup_args(receiver),root,env)
        publish_launcher(receiver)
        if modular.checked_runtime(root/modular.RUNTIME,modular.identity(root))!=modular.checked_runtime(candidate/'Script/RuntimeSeed',modular.identity(root)):
            raise ValueError('Runtime importé différent du runtime produit.')
        # Publish only the clean candidate, not the two working copies or their reports.
        inventory(candidate)
        staged=base/'candidate.zip';archive(candidate,staged)
        with output.open('xb') as f:
            try:
                with staged.open('rb') as src: shutil.copyfileobj(src,f,1024*1024)
            except BaseException:
                f.close();output.unlink(missing_ok=True);raise
    print('Candidat autonome produit. Qualification Windows propre et signature encore requises.',flush=True)
    return output

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--python-home',type=Path,required=True,help='Installation CPython officielle propre, même version que le producteur');parser.add_argument('--output',type=Path,required=True);a=parser.parse_args()
    try: build(ROOT.parent.parent,a.python_home,a.output)
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as exc: print('Production refusée : '+str(exc),file=sys.stderr);sys.exit(1)
