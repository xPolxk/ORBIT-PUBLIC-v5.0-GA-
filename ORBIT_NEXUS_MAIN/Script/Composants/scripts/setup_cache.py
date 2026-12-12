"""Local disposable caches; never reuse an old executable as a new build."""
import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from scripts.odk_core.report import atomic_json
from scripts.odk_core.bundle import ordinary

PYINSTALLER = 'pyinstaller==6.22.3'
PROBE = """import importlib.metadata as m,json,sys,sysconfig
print(json.dumps({'python':sys.version,'base':sys.base_prefix,'prefix':sys.prefix,'platform':sysconfig.get_platform(),'packages':{d.metadata['Name'].lower().replace('_','-'):d.version for d in m.distributions() if d.metadata['Name']}}))
"""


def pins(root, *, include_odk=True):
    lines=[PYINSTALLER]
    for name in ('requirements.txt','requirements-odk.txt') if include_odk else ('requirements.txt',):
        lines.extend((root/name).read_text(encoding='utf-8-sig').splitlines())
    result={}
    for line in lines:
        line=line.split('#',1)[0].strip()
        if not line: continue
        match=re.fullmatch(r'([A-Za-z0-9_.-]+)==([A-Za-z0-9_.+-]+)',line)
        if not match: return None
        result[match[1].lower().replace('_','-')]=match[2]
    return result


def inventory(python,root):
    try:
        data=json.loads(subprocess.check_output([str(python),'-I','-c',PROBE],cwd=root,timeout=20,stderr=subprocess.DEVNULL,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0)))
        if not isinstance(data.get('packages'),dict): return None
        if Path(data['prefix']).resolve()!=(root/'.build-venv').resolve(): return None
        return data
    except (OSError,ValueError,TypeError,KeyError,AttributeError,subprocess.SubprocessError): return None


def matches(required,info):
    return required is not None and info is not None and all(info['packages'].get(k)==v for k,v in required.items())


def flag(log,name,value):
    line=f'ODK_BUILD_FLAG {name} {int(value)}'
    print(line,flush=True); log.write(line+'\n'); log.flush()


def runtime_pins(required):
    """The app imports QtCore/Gui/Widgets/Test, all in Essentials. Keep ODK pins."""
    if required is None or 'pyside6' not in required: return required
    result=dict(required); version=result.pop('pyside6')
    for key in ('pyside6-essentials','shiboken6'):
        if key in result and result[key]!=version:
            raise RuntimeError('Versions Qt incompatibles.')
        result[key]=version
    return result


def dependencies(python,root,log,run_stage,*,measurements=None,slim=False,include_odk=True):
    def reuse(value):
        flag(log,'dependencies_reused',value)
        if measurements is not None: measurements['dependencies_reused']=int(value)
    required=pins(root,include_odk=include_odk)
    if slim: required=runtime_pins(required)
    info=inventory(python,root)
    if matches(required,info):
        try:
            run_stage('Vérification des dépendances réutilisées',[python,'-m','pip','check'],log,root)
            reuse(True)
            return info
        except RuntimeError: pass
    if slim and required is not None:
        run_stage('Installation ciblée Qt Essentials'+(' et ODK' if include_odk else ''),[python,'-m','pip','install','--disable-pip-version-check','--no-compile',*[f'{name}=={version}' for name,version in sorted(required.items())]],log,root)
    else:
        args=[python,'-m','pip','install','--disable-pip-version-check','-r',root/'requirements.txt',PYINSTALLER]
        if include_odk: args.extend(['-r',root/'requirements-odk.txt'])
        run_stage('Installation des dépendances',args,log,root)
    run_stage('Vérification des dépendances',[python,'-m','pip','check'],log,root)
    info=inventory(python,root)
    if info is None or (required is not None and not matches(required,info)):
        raise RuntimeError('Environnement de compilation incohérent.')
    reuse(False)
    return info


def cache_key(root,info):
    payload={'format':1,'root':str(root.resolve()),'environment':info,
             'build_recipe':hashlib.sha256((root/'scripts'/'build_windows.py').read_bytes()).hexdigest()}
    return hashlib.sha256(json.dumps(payload,sort_keys=True).encode()).hexdigest()


def begin_cache(root,key):
    """Consume prior validated cache marker before touching cache files."""
    base=root/'.build'; base.mkdir(exist_ok=True)
    if not ordinary(base,directory=True): raise OSError('Dossier de compilation non ordinaire.')
    receipt=base/'cache-ready.json'; selected=None
    if os.path.lexists(receipt):
        if not ordinary(receipt): raise OSError('Marqueur de cache non ordinaire.')
        try:
            if receipt.stat().st_size<=4096:
                value=json.loads(receipt.read_text(encoding='utf-8')); name=value.get('folder','')
                if value.get('key')==key and re.fullmatch(r'cache-[A-Za-z0-9_-]+',name):
                    path=base/name
                    if path.exists() and ordinary(path,directory=True): selected=path
        except (OSError,ValueError,TypeError,AttributeError): pass
        receipt.unlink()
    reused=selected is not None
    if not reused: selected=Path(tempfile.mkdtemp(prefix='cache-',dir=base))
    return selected,reused


def finish_cache(root,key,path):
    atomic_json(root/'.build'/'cache-ready.json',{'key':key,'folder':path.name})


def build_paths(cache, source):
    """Reuse analysis only for byte-identical sources; output always fresh.

    PyInstaller's timestamp checks alone cannot detect an older file copied
    over a newer one. A source change gets fresh analysis, retaining only
    the dependency/binary cache. No previous EXE is a candidate.
    """
    if not re.fullmatch(r'[0-9a-f]{64}',source): raise ValueError('Empreinte invalide.')
    folder=cache/('analysis-'+source)
    existed=folder.exists()
    folder.mkdir(exist_ok=True)
    if not ordinary(folder,directory=True): raise OSError('Cache analyse non ordinaire.')
    for name in ('spec','work'):
        path=folder/name; path.mkdir(exist_ok=True)
        if not ordinary(path,directory=True): raise OSError('Sous-dossier cache non ordinaire.')
    return folder/'spec',folder/'work',existed
