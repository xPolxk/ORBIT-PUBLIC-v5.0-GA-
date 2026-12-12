"""Check a locally produced complete portable archive, then start its real Windows EXE.
The Python harness is external; the child gets only Windows system paths and isolated data.
This is not proof of physical absence of Python, a signature, or a full GA qualification.
"""
import argparse
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import zipfile

ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path: sys.path.insert(0,str(ROOT))
from scripts import setup_modular as modular, native_launcher
from scripts.odk_core.report import atomic_json, file_hash
from scripts.odk_core.process import execute
from scripts.rd_modulaire import payload

MAX_TOTAL=2*1024**3
MAX_FILES=10000
MAX_FILE=512*1024**2


# Windows device names are forbidden even when followed by an extension.
_RESERVED_NAMES = frozenset({'CON', 'PRN', 'AUX', 'NUL',
    *(f'COM{i}' for i in '123456789¹²³'), *(f'LPT{i}' for i in '123456789¹²³')})


def _valid_member_path(name, path):
    if path.is_absolute() or path.as_posix() != name or '\\' in name or ':' in name:
        return False
    for part in path.parts:
        if part in ('', '.', '..') or part.endswith((' ', '.')):
            return False
        if any(ord(char) < 32 or char in '<>"|?*' for char in part):
            return False
        if part.split('.')[0].rstrip(' ').upper() in _RESERVED_NAMES:
            return False
    return True


def archive_members(archive):
    """Validate file-only ZIP inventory before any extraction."""
    infos = archive.infolist()
    if not infos or len(infos) > MAX_FILES:
        raise ValueError('Invalid member count')
    total = 0
    directories = set()
    files = set()
    for item in infos:
        name = item.filename
        path = PurePosixPath(name)
        regular_file = stat.S_IFMT(item.external_attr >> 16) in (0, stat.S_IFREG)
        if item.orig_filename != name or item.is_dir() or not regular_file or item.flag_bits & 1:
            raise ValueError('Unsafe archive member')
        if not _valid_member_path(name, path):
            raise ValueError('Unsafe archive member')
        key = name.casefold()
        parents = {parent.as_posix().casefold() for parent in path.parents if parent != PurePosixPath('.')}
        if key in files or key in directories or parents & files:
            raise ValueError('Conflicting archive member')
        files.add(key)
        directories.update(parents)
        total += item.file_size
        if total > MAX_TOTAL or item.file_size > MAX_FILE:
            raise ValueError('Archive size limit')
    return infos


def inspect_candidate(root, archive_path, target, *, include_odk=True):
    wanted=modular.identity(root)
    expected_runtime=modular.checked_runtime(root/modular.RUNTIME,wanted)
    expected_receipt=modular.load_receipt(root/modular.RUNTIME/modular.RECEIPT,wanted)
    if expected_receipt is None: raise ValueError('Producer qualification absent')
    if not payload.plain(archive_path) or archive_path.stat().st_size>MAX_TOTAL: raise ValueError('Invalid archive')
    before=file_hash(archive_path)
    # target is a new private temporary directory, never a user's installation.
    if not payload.plain(target,True) or any(target.iterdir()): raise ValueError('Empty staging directory required')
    with zipfile.ZipFile(archive_path) as z:
        infos=archive_members(z)
        # Reject arbitrary extra files, even if they have valid CRCs. The same
        # explicit inventory used by the producer is checked independently here.
        kit=modular.portable_kit_files(root) if include_odk else {}
        runtime=root/modular.RUNTIME
        native=payload.read_json(runtime/payload.RUNTIME,2*1024**2)['native_files']
        active=payload.resolve(runtime); m=payload.verify(active,wanted['payload_id'],wanted['dependency_contract'])
        prefix=f'{modular.RUNTIME}/{payload.PAYLOADS}/{active.name}/'
        expected={'ORBIT.exe','.orbit-launch-mode','LANCER.bat','LIRE_AVANT.txt',modular.EXPORT,*kit,
                  *(f'{modular.RUNTIME}/{name}' for name in native),
                  *(f'{modular.RUNTIME}/{name}' for name in (payload.RUNTIME,payload.POINTER,modular.RECEIPT)),
                  *(prefix+name for name in (*m['files'],'manifest.json'))}
        if {i.filename for i in infos}!=expected: raise ValueError('Unexpected archive inventory')
        for item in infos:
            dest=target.joinpath(*PurePosixPath(item.filename).parts); dest.parent.mkdir(parents=True,exist_ok=True)
            with z.open(item) as src,dest.open('xb') as dst: shutil.copyfileobj(src,dst,1024*1024)
    dest=target/modular.RUNTIME
    if (file_hash(archive_path)!=before or (include_odk and modular.identity(target)!=wanted) or
        modular.checked_runtime(dest,wanted)!=expected_runtime or payload.resolve(dest).name!=wanted['payload_id'] or
        modular.load_receipt(dest/modular.RECEIPT,wanted)!=expected_receipt or
        payload.read_json(target/modular.EXPORT,8192)!=expected_receipt or
        any((target/name).read_bytes()!=raw for name,raw in kit.items()) or
        (target/'LANCER.bat').read_bytes()!=(root/'LANCER.bat').read_bytes() or
        (target/'LIRE_AVANT.txt').read_bytes()!=modular.portable_notice(include_odk) or
        (target/'ORBIT.exe').read_bytes()!=native_launcher.launcher_bytes() or
        (target/'.orbit-launch-mode').read_bytes()!=b'modular\r\n'):
        raise ValueError('Candidate differs from exact producer')
    return {'archive_sha256':before,'runtime_sha256':expected_runtime,'payload_id':wanted['payload_id'],'files':len(infos),'include_odk':include_odk,'launcher_sha256':native_launcher.SHA256}


def reduced_environment(base, work, system_root):
    env={k:v for k,v in base.items() if not k.upper().startswith(('PYTHON','CONDA','VIRTUAL_ENV','QT_','ORBIT_','_PYI','PYINSTALLER'))}
    # Avoid casing duplicates in PATH on Windows.
    for key in list(env):
        if key.upper() in ('PATH','APPDATA','LOCALAPPDATA','TEMP','TMP','TMPDIR'): env.pop(key)
    env['PATH']=str(system_root/'System32')+';'+str(system_root)
    for name in ('APPDATA','LOCALAPPDATA','TEMP','TMP','TMPDIR'):
        path=work/name; path.mkdir(); env[name]=str(path)
    return env


def run_native_probe(target, payload_id, marker, work, env):
    # The launcher waits for a child runtime. Use the existing ODK process-tree
    # cancellation instead of subprocess.run(timeout), which kills only the parent.
    status, code, _raw, _elapsed = execute(
        [str(target/'ORBIT.exe'), '--rd-payload', payload_id, '--selftest', str(marker)],
        work, env, 120, threading.Event())
    if status != 'OK' or code != 0:
        raise ValueError('Native startup failed or timed out')
    if not marker.exists() or not payload.plain(marker) or marker.stat().st_size > 1024:
        raise ValueError('Native startup proof invalid')
    if marker.read_text(encoding='utf-8-sig').strip() != 'Autotest terminé : code 0':
        raise ValueError('Native startup proof missing')


def staged_inventory(target):
    """Hash the exact staged tree; reject added links, files and directories.

    Never descend into junctions or symlinks. Bound the work even if a probe
    creates unexpected files. Only compare inventories locally, not in ODK logs.
    """
    if not payload.plain(target, True):
        raise ValueError('Unsafe staging root')
    result = {}
    pending = [target]
    total = 0
    while pending:
        folder = pending.pop()
        for item in folder.iterdir():
            name = item.relative_to(target).as_posix()
            if len(result) >= MAX_FILES * 2:
                raise ValueError('Staging inventory limit')
            if payload.plain(item, True):
                result[name] = ('directory',)
                pending.append(item)
            elif payload.plain(item):
                size = item.stat().st_size
                total += size
                if size > MAX_FILE or total > MAX_TOTAL:
                    raise ValueError('Staging size limit')
                result[name] = ('file', size, file_hash(item))
            else:
                raise ValueError('Unsafe staging entry')
    return result


def verify_post_start(target, archive, before, archive_digest):
    if not payload.plain(archive) or file_hash(archive) != archive_digest:
        raise ValueError('Archive changed during native startup')
    if staged_inventory(target) != before:
        raise ValueError('Staged package changed during native startup')


def native_start(root, archive, *, include_odk=True):
    """Return evidence only after the actual launcher exited successfully."""
    if os.name!='nt': raise OSError('Windows native requis')
    with tempfile.TemporaryDirectory(prefix='orbit-portable-probe-') as tmp:
        work=Path(tmp); target=work/'candidate'; target.mkdir()
        result=inspect_candidate(root,archive,target,include_odk=include_odk)
        before=staged_inventory(target)
        marker=work/'probe.txt'; env=reduced_environment(os.environ,work,Path(os.environ['SystemRoot']))
        run_native_probe(target, result['payload_id'], marker, work, env)
        verify_post_start(target, archive, before, result['archive_sha256'])
        result.update(staging_unchanged=True, native_exit_code=0,native_probe_ok=True,reduced_path=True,windows_native=True,physical_python_absence_certified=False)
        return result


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--report',type=Path,required=True); p.add_argument('--archive',type=Path,default=ROOT/'ORBIT_MODULAIRE_PORTABLE_ODK.zip'); p.add_argument('--minimal',action='store_true'); a=p.parse_args()
    result={'status':'NON_EXECUTE','stage':'platform','windows_native':False,'physical_python_absence_certified':False,'reduced_path':False}
    try:
        if os.name!='nt': return 2
        result.update(status='ECHEC',windows_native=True,stage='inventory_and_startup')
        result.update(native_start(ROOT,a.archive.resolve(),include_odk=not a.minimal))
        result.update(status='OK_AUTOTEST_PORTABLE',stage='complete'); return 0
    except (OSError,ValueError,TypeError,KeyError,RuntimeError,zipfile.BadZipFile,subprocess.SubprocessError) as exc:
        result['reason']=type(exc).__name__; return 1
    finally:
        atomic_json(a.report.resolve(),result); print(result['status'],result['stage'])


if __name__=='__main__': sys.exit(main())
