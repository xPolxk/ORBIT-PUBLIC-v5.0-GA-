"""Experimental trusted-local deployment of a previously Windows-qualified EXE.
No network download, no claim of local full qualification, no archive extraction paths.
Hashes detect corruption and revision mismatches, not authenticity.
"""
import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path: sys.path.insert(0,str(ROOT))
from scripts import setup_fast
from scripts.build_windows import build_lock, is_windows_executable, run_selftest
from scripts.odk_core.bundle import ordinary
from scripts.odk_core.process import exclusive
from scripts.odk_core.report import source_hash, harness_hash, file_hash, atomic_json

ARCHIVE='ORBIT_PRECOMPILE.zip'
DEPLOYMENT='.orbit-precompiled-local.json'
MAX_EXE=256*1024*1024
KEYS={'format','source_sha256','test_suite_sha256','exe_sha256','exe_bytes','qualification'}


def identity(root):
    return source_hash(root),harness_hash(root)


def validate_manifest(data,root):
    if not isinstance(data,dict) or set(data)!=KEYS or type(data['format']) is not int or data['format']!=1:
        raise ValueError('Manifeste invalide.')
    for key in ('source_sha256','test_suite_sha256','exe_sha256'):
        if not isinstance(data[key],str) or not re.fullmatch('[a-f0-9]{64}',data[key]):
            raise ValueError('Empreinte invalide.')
    if type(data['exe_bytes']) is not int or not 1<=data['exe_bytes']<=MAX_EXE:
        raise ValueError('Taille EXE invalide.')
    if data['qualification']!='windows_setup_ok': raise ValueError('Qualification non déclarée.')
    if identity(root)!=(data['source_sha256'],data['test_suite_sha256']):
        raise ValueError('Sources ou tests différents de la version précompilée.')
    return data


def read_candidate(root,archive,candidate):
    if not ordinary(archive) or archive.stat().st_size>MAX_EXE+65536:
        raise ValueError('Archive non ordinaire ou trop volumineuse.')
    with zipfile.ZipFile(archive) as z:
        if sorted(z.namelist())!=['ORBIT.exe','manifest.json']:
            raise ValueError('Contenu inattendu ou dupliqué.')
        if z.getinfo('manifest.json').file_size>4096:
            raise ValueError('Manifeste trop volumineux.')
        data=validate_manifest(json.loads(z.read('manifest.json')),root)
        if z.getinfo('ORBIT.exe').file_size!=data['exe_bytes']:
            raise ValueError('Taille EXE différente.')
        with z.open('ORBIT.exe') as src, candidate.open('xb') as dst:
            shutil.copyfileobj(src,dst,1024*1024)
        if candidate.stat().st_size!=data['exe_bytes'] or file_hash(candidate)!=data['exe_sha256'] or not is_windows_executable(candidate):
            raise ValueError('EXE corrompu ou invalide.')
    return data


def export(root,archive):
    # This gate requires the *existing* full local ODK SETUP receipt, not the deployment itself.
    if not setup_fast.verified(root): raise ValueError('Aucun EXE local qualifié pour ces sources et tests.')
    exe=root/'ORBIT.exe'; source,harness=identity(root)
    data={'format':1,'source_sha256':source,'test_suite_sha256':harness,'exe_sha256':file_hash(exe),
          'exe_bytes':exe.stat().st_size,'qualification':'windows_setup_ok'}
    validate_manifest(data,root)
    with tempfile.TemporaryDirectory(prefix='.orbit-export-',dir=root) as temp:
        temp=Path(temp); out=temp/'package.zip'
        # The EXE is already compressed; storing avoids redundant deflation.
        with zipfile.ZipFile(out,'w',compression=zipfile.ZIP_STORED) as z:
            z.write(exe,'ORBIT.exe'); z.writestr('manifest.json',json.dumps(data,sort_keys=True))
        read_candidate(root,out,temp/'check.exe')
        if not setup_fast.verified(root): raise ValueError('La qualification a changé pendant l’export.')
        os.replace(out,archive)


def verified_install(root):
    """Local receipt of a native probe, explicitly not a full ODK qualification."""
    try:
        data=setup_fast.read_local(root/DEPLOYMENT)
        validate_manifest(data,root)
        exe=root/'ORBIT.exe'
        return (ordinary(exe) and is_windows_executable(exe) and exe.stat().st_size==data['exe_bytes']
                and file_hash(exe)==data['exe_sha256'] and identity(root)==(data['source_sha256'],data['test_suite_sha256']))
    except (OSError,ValueError,TypeError,KeyError,AttributeError): return False


def install(root,archive,*,probe=run_selftest):
    started=time.monotonic()
    with tempfile.TemporaryDirectory(prefix='.orbit-deploy-',dir=root) as tmp:
        candidate=Path(tmp)/'ORBIT.exe'
        data=read_candidate(root,archive,candidate)
        checked=time.monotonic()
        # Keep all native/Qt smoke tests. Full unit suite was on the producer.
        with (Path(tmp)/'probe.log').open('w',encoding='utf-8') as log:
            probe(candidate,log)
        tested=time.monotonic()
        if identity(root)!=(data['source_sha256'],data['test_suite_sha256']) or file_hash(candidate)!=data['exe_sha256']:
            raise ValueError('Sources, contrôles ou candidat modifiés pendant le déploiement.')
        # The receipt describes a tested candidate, and cannot validate the previous
        # binary unless its bytes are already identical. Publish executable last.
        atomic_json(root/DEPLOYMENT,data)
        os.replace(candidate,root/'ORBIT.exe')
        published=time.monotonic()
    # No ODK SETUP receipt is manufactured on the receiving computer.
    return {'verification_s':round(checked-started,3),'autotest_s':round(tested-checked,3),
            'publication_s':round(published-tested,3),'total_s':round(time.monotonic()-started,3)}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['export','install']); args=parser.parse_args()
    if os.name!='nt': print('Windows requis.'); return 1
    archive=ROOT/ARCHIVE
    try:
        with exclusive(ROOT),build_lock(ROOT):
            if args.action=='export':
                export(ROOT,archive); print(f'Archive locale : {ARCHIVE}')
            else:
                print('Utiliser uniquement une archive provenant d’un producteur de confiance. Vérification SHA-256 ≠ signature.')
                print(json.dumps(install(ROOT,archive),ensure_ascii=False))
                print('EXE déployé et autotesté. Aucune nouvelle compilation ni qualification ODK complète locale.')
        return 0
    except (OSError,ValueError,RuntimeError,zipfile.BadZipFile,KeyError) as exc:
        print(f'Déploiement/export refusé : {exc}'); return 1

if __name__=='__main__': sys.exit(main())
