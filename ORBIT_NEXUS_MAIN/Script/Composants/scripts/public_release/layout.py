"""Public distribution: strict immutable inventory, new destination only, no data migration."""
import hashlib
import json
import os
import shutil
import stat
import tempfile
from pathlib import Path, PurePosixPath

MANIFEST='Script/PUBLIC_MANIFEST.json'
FOLDERS=('Docs','ODK','ODK/Rapport ODK','ODK/Read me','Read me','Script','Script/Composants','Script/Launchers')

def ordinary(p,directory=False):
    s=p.lstat()
    return not getattr(s,'st_file_attributes',0)&0x400 and (stat.S_ISDIR(s.st_mode) if directory else stat.S_ISREG(s.st_mode) and s.st_nlink==1)

def digest(p):
    h=hashlib.sha256()
    with p.open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''): h.update(chunk)
    return h.hexdigest()

def safe_name(name):
    p=PurePosixPath(name)
    return (isinstance(name,str) and not p.is_absolute() and p.as_posix()==name and '\\' not in name and ':' not in name
            and all(part not in ('','.','..') and not part.endswith(('.', ' ')) and part.split('.')[0].casefold() not in ('con','prn','aux','nul',*(f'com{i}' for i in range(1,10)),*(f'lpt{i}' for i in range(1,10))) for part in p.parts)
            and (name=='Setup.exe' or p.parts[0] in ('Script','Docs','ODK','Read me')) and name!=MANIFEST)

def checked_file(root,name):
    if not safe_name(name): raise ValueError('Chemin non autorisé dans le manifeste.')
    p=root/name
    for folder in (root,*reversed(p.parents[:len(PurePosixPath(name).parts)-1])):
        if not ordinary(folder,True): raise ValueError('Lien ou dossier non ordinaire.')
    if not ordinary(p): raise ValueError('Fichier non ordinaire.')
    return p

def inventory(root):
    root=Path(root); path=root/MANIFEST
    if not ordinary(root,True) or not ordinary(root/'Script',True) or not ordinary(path) or path.stat().st_size>8*1024*1024: raise ValueError('Manifeste public invalide.')
    data=json.loads(path.read_text(encoding='utf-8'))
    files=data.get('files') if isinstance(data,dict) and data.get('format')==1 else None
    if not isinstance(files,dict) or not 1<=len(files)<=30000 or len({n.casefold() for n in files})!=len(files): raise ValueError('Inventaire public invalide.')
    if not {'Setup.exe','ODK/ODK.exe','Script/Launchers/ORBIT.exe','Script/Composants/app.py'}<=set(files): raise ValueError('Composants obligatoires absents.')
    if data.get('candidate') in ('PUBLIC-BIS.3','PUBLIC-BIS.3-AUTONOME') and 'Script/Launchers/Splash.exe' not in files: raise ValueError('Animation approuvée absente.')
    for name,value in files.items():
        p=checked_file(root,name)
        if not isinstance(value,dict) or p.stat().st_size!=value.get('bytes') or digest(p)!=value.get('sha256'): raise ValueError('Empreinte de composant incorrecte.')
    return files

def create_destination(source,destination,notify=lambda *a:None):
    source=Path(source).absolute(); destination=Path(destination).absolute()
    files=inventory(source); notify('Composants vérifiés',1,3)
    if source.resolve()==destination.resolve(): return source
    # No overwrite, no merge with existing or linked folders, no copy of local reports/data.
    if os.path.lexists(destination) or source.resolve() in destination.resolve().parents or destination.resolve() in source.resolve().parents:
        raise ValueError('Choisissez un nouveau dossier distinct, inexistant.')
    if not destination.parent.is_dir() or not ordinary(destination.parent,True): raise ValueError('Le dossier parent doit exister et ne pas être un lien.')
    for parent in destination.parent.parents:
        if not ordinary(parent,True): raise ValueError('Destination traversant un lien.')
    with tempfile.TemporaryDirectory(prefix='.orbit-preparation-',dir=destination.parent) as tmp:
        candidate=Path(tmp)/'ORBIT'; candidate.mkdir()
        for folder in FOLDERS: (candidate/folder).mkdir(parents=True,exist_ok=True)
        for i,name in enumerate(files):
            target=candidate/name; target.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(checked_file(source,name),target)
            if i%20==0: notify('Copie des composants',i+1,len(files))
        shutil.copyfile(source/MANIFEST,candidate/MANIFEST)
        inventory(candidate)
        if os.path.lexists(destination): raise FileExistsError('Destination créée entre-temps.')
        os.rename(candidate,destination)
    return destination

def publish_launcher(root):
    root=Path(root); source=root/'Script/Launchers/ORBIT.exe'; target=root/'ORBIT.exe'
    internal=root/'Script/Composants/ORBIT.exe'
    if not ordinary(source) or not ordinary(internal): raise ValueError('Lanceur ou runtime absent.')
    if os.path.lexists(target):
        if not ordinary(target) or digest(source)!=digest(target): raise ValueError('Lanceur existant différent, conservé.')
    else:
        # Exclusive create, never overwrite another executable.
        with target.open('xb') as f: f.write(source.read_bytes())
    return target
