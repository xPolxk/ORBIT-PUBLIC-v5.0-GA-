"""R&D only: immutable app payload beside a separately built native runtime.
No code from an archive is executed until it passes the local integrity contract.
This contract is not a signature and does not establish a trusted publisher.
"""
import ast
import hashlib
import json
import os
import re
import stat
import tempfile
from pathlib import Path, PurePosixPath

MAX_BYTES=32*1024*1024
MAX_FILES=2048
HEX=re.compile(r'[a-f0-9]{64}\Z')
PAYLOADS='.orbit-rd-payloads'
POINTER='rd-active.json'
RUNTIME='rd-runtime.json'


def plain(path, directory=False):
    info=path.lstat()
    return not getattr(info,'st_file_attributes',0)&0x400 and (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink==1)


def canonical(value):
    return json.dumps(value,ensure_ascii=True,sort_keys=True,separators=(',',':')).encode('ascii')


def digest(value): return hashlib.sha256(value).hexdigest()


def allowed(name):
    if not isinstance(name,str) or '\\' in name or ':' in name or not name or len(name)>240: return False
    p=PurePosixPath(name)
    if p.is_absolute() or p.as_posix()!=name or any(part in ('','.','..') or part.endswith((' ','.')) for part in p.parts): return False
    if any(part=='__pycache__' or part.startswith('.') for part in p.parts): return False
    return name in ('app.py','requirements.txt') or (len(p.parts)>=2 and p.parts[0]=='orbit' and (p.suffix=='.py' or (len(p.parts)>=3 and p.parts[1]=='assets' and p.suffix.lower() not in ('.pyc','.pyo','.dll','.pyd','.exe'))))


def inventory(root,*,manifest=False,source=False):
    """Only source program files, no mutable history, reports or external links."""
    found={}
    def add(path):
        name=path.relative_to(root).as_posix()
        if not allowed(name) or not plain(path): raise ValueError('Fichier payload non autorisé.')
        if len(found)>=MAX_FILES or name.casefold() in {key.casefold() for key in found}: raise ValueError('Inventaire payload invalide.')
        if path.stat().st_size>MAX_BYTES: raise ValueError('Fichier payload trop volumineux.')
        found[name]=path
    for name in ('app.py','requirements.txt'): add(root/name)
    orbit=root/'orbit'
    if not plain(orbit,True): raise ValueError('Dossier orbit non ordinaire.')
    for folder,dirs,files in os.walk(orbit,followlinks=False):
        folder=Path(folder)
        if source: dirs[:]=[d for d in dirs if d!='__pycache__']
        for name in dirs:
            if not plain(folder/name,True): raise ValueError('Dossier payload non ordinaire.')
        for name in files:
            path=folder/name
            if source and path.suffix in ('.pyc','.pyo'): continue
            add(path)
    if not source:
        expected={'app.py','requirements.txt','orbit'}|({'manifest.json'} if manifest else set())
        if {p.name for p in root.iterdir()}!=expected: raise ValueError('Fichier supplémentaire dans le payload.')
    if sum(p.stat().st_size for p in found.values())>MAX_BYTES: raise ValueError('Payload trop volumineux.')
    return found


def contract(files):
    """Conservative static import signature; dynamic behavior still needs native qualification."""
    imports=set()
    for name,raw in files.items():
        if not name.endswith('.py'): continue
        tree=ast.parse(raw,filename=name)
        compile(tree,name,'exec')  # Syntax/bytecode generation, not execution.
        for node in ast.walk(tree):
            if isinstance(node,(ast.Import,ast.ImportFrom)):
                imports.add(ast.dump(node,include_attributes=False))
            elif isinstance(node,ast.Call):
                func=node.func
                if (isinstance(func,ast.Name) and func.id in ('__import__','import_module')) or (isinstance(func,ast.Attribute) and func.attr=='import_module'):
                    imports.add(ast.dump(node,include_attributes=False))
    return digest(canonical({'format':1,'requirements':digest(files['requirements.txt']),'imports':sorted(imports)}))


def manifest_for(files):
    contents={name:{'sha256':digest(raw),'bytes':len(raw)} for name,raw in sorted(files.items())}
    body={'format':1,'dependency_contract':contract(files),'files':contents}
    return {**body,'payload_id':digest(canonical(body))}


def read_json(path,max_bytes=512*1024):
    if not plain(path) or path.stat().st_size>max_bytes: raise ValueError('Manifeste non ordinaire ou trop volumineux.')
    return json.loads(path.read_text(encoding='utf-8'))


def read_files(root,*,source):
    paths=inventory(root,source=source,manifest=not source)
    files={name:path.read_bytes() for name,path in paths.items()}
    if sum(map(len,files.values()))>MAX_BYTES: raise ValueError('Payload trop volumineux.')
    return files


def verify(root,expected_id=None,expected_contract=None):
    if not plain(root,True): raise ValueError('Payload non ordinaire.')
    declared=read_json(root/'manifest.json')
    files=read_files(root,source=False); actual=manifest_for(files)
    if declared!=actual or (expected_id is not None and actual['payload_id']!=expected_id) or (expected_contract is not None and actual['dependency_contract']!=expected_contract):
        raise ValueError('Payload altéré ou runtime incompatible.')
    return actual


def runtime_contract(portable):
    data=read_json(portable/RUNTIME,2*1024*1024)
    if not isinstance(data,dict) or data.get('format')!=1 or not isinstance(data.get('dependency_contract'),str) or not HEX.fullmatch(data['dependency_contract']):
        raise ValueError('Runtime R&D absent ou incompatible.')
    return data['dependency_contract']


def stage(source,portable):
    files=read_files(source,source=True); manifest=manifest_for(files)
    if manifest['dependency_contract']!=runtime_contract(portable): raise ValueError('Nouvelles dépendances : reconstruire le runtime.')
    base=portable/PAYLOADS; base.mkdir(exist_ok=True)
    if not plain(base,True): raise ValueError('Dossier payloads non ordinaire.')
    final=base/manifest['payload_id']
    if final.exists(): verify(final,manifest['payload_id'],manifest['dependency_contract']); return manifest['payload_id']
    with tempfile.TemporaryDirectory(prefix='.stage-',dir=base) as tmp:
        candidate=Path(tmp)/'payload'; candidate.mkdir()
        for name,raw in files.items():
            path=candidate/name; path.parent.mkdir(parents=True,exist_ok=True); path.write_bytes(raw)
        (candidate/'manifest.json').write_bytes(canonical(manifest))
        verify(candidate,manifest['payload_id'],manifest['dependency_contract'])
        os.rename(candidate,final)
    return manifest['payload_id']


def resolve(portable,payload_id=None):
    if payload_id is None:
        pointer=read_json(portable/POINTER,4096)
        if not isinstance(pointer,dict) or set(pointer)!={'payload_id'}: raise ValueError('Pointeur invalide.')
        payload_id=pointer['payload_id']
    if not isinstance(payload_id,str) or not HEX.fullmatch(payload_id): raise ValueError('Identifiant payload invalide.')
    base=portable/PAYLOADS
    if not plain(base,True): raise ValueError('Dossier payloads non ordinaire.')
    path=base/payload_id; verify(path,payload_id,runtime_contract(portable)); return path


def update(source,portable,probe,*,before_publish=None):
    """The active pointer changes only after candidate verification and a successful probe."""
    payload_id=stage(source,portable)
    path=resolve(portable,payload_id)
    probe(payload_id,path)
    resolve(portable,payload_id)
    if manifest_for(read_files(source,source=True))['payload_id']!=payload_id: raise ValueError('Sources modifiées pendant l’autotest.')
    if before_publish is not None: before_publish(payload_id)
    activate(portable,payload_id)
    return payload_id


def activate(portable,payload_id):
    # Caller holds the build lock and has completed the candidate probe.
    resolve(portable,payload_id)
    with tempfile.TemporaryDirectory(prefix='.pointer-',dir=portable.parent) as temp:
        pointer=Path(temp)/POINTER
        with pointer.open('wb') as f: f.write(canonical({'payload_id':payload_id})); f.flush(); os.fsync(f.fileno())
        os.replace(pointer,portable/POINTER)
    return payload_id
