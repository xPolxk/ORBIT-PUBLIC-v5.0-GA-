"""Build Windows natif, avec journal UTF-8 et publication après réussite."""
import os
import contextlib
import io
import time
from concurrent.futures import ThreadPoolExecutor
import hashlib
import platform
import struct
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path: sys.path.insert(0,str(ROOT))
from scripts.odk_core.build_progress import BuildProgress
from scripts.odk_core.report import source_hash, harness_hash
from scripts import setup_cache


@contextlib.contextmanager
def build_lock(root, *, filename='.orbit-build.lock'):
    """Independent OS lock: also covers direct invocations of this script."""
    with (root / filename).open('a+b') as handle:
        if handle.tell() == 0:
            handle.write(b'0'); handle.flush()
        handle.seek(0)
        if os.name == 'nt':
            import msvcrt
            acquire = lambda: msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            release = lambda: msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            acquire = lambda: fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            release = lambda: fcntl.flock(handle, fcntl.LOCK_UN)
        try:
            acquire()
        except OSError as exc:
            raise RuntimeError('Compilation déjà en cours : verrou de compilation occupé.') from exc
        try:
            yield
        finally:
            handle.seek(0); release()


def new_workspace(root):
    """Never clean or reuse another attempt's intermediates."""
    base = root / '.build'
    base.mkdir(exist_ok=True)
    if not setup_cache.ordinary(base,directory=True): raise OSError('Dossier de compilation non ordinaire.')
    workspace = Path(tempfile.mkdtemp(prefix='attempt-', dir=base))
    for name in ('spec', 'work', 'dist', 'cache'):
        (workspace / name).mkdir()
    return workspace


def is_windows_executable(path):
    """Contrôle structurel minimal (ne prouve pas que le programme démarre)."""
    try:
        with Path(path).open('rb') as stream:
            if stream.read(2) != b'MZ':
                return False
            stream.seek(0x3c)
            offset = struct.unpack('<I', stream.read(4))[0]
            if not 64 <= offset <= Path(path).stat().st_size - 4:
                return False
            stream.seek(offset)
            return stream.read(4) == b'PE\x00\x00'
    except (OSError, struct.error):
        return False


def run_stage(label, args, log, root=ROOT, *, extra_env=None, timeout=600):
    def say(line):
        print(line, flush=True)
        log.write(line + '\n')
        log.flush()
    say('\n=== ' + label + ' ===')
    say(subprocess.list2cmdline([str(x) for x in args]))
    env = dict(os.environ, PYTHONUTF8='1', PYTHONIOENCODING='utf-8', PYTHONUNBUFFERED='1')
    if extra_env: env.update(extra_env)
    from scripts.odk_core.process import execute
    import threading
    status,code,raw,_=execute(args,root,env,timeout,threading.Event(),on_line=say)
    if status=='DELAI_DEPASSE': raise RuntimeError(f'{label} : délai dépassé')
    if status!='OK' or code: raise RuntimeError(f'{label} : code de sortie {code} ({status})')


def executable_sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024*1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def run_selftest(candidate, log, *, timeout=90, command=None, label='Autotest EXE', output=print):
    def say(line):
        log.write(line + '\n'); log.flush()
        if output is not None: output(line, flush=True)  # Local output only.
    say(f'\n=== {label} : Qt réel hors écran, base temporaire ===')
    report=Path(candidate).with_suffix('.selftest.txt')
    try:
        result = subprocess.run([str(x) for x in (command if command is not None else [candidate])] + ['--selftest', str(report)], timeout=timeout,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f'{label} : délai dépassé. Ancien EXE conservé.') from exc
    if result.stdout:
        say(result.stdout.decode('utf-8', errors='replace'))
    if report.is_file():
        say(report.read_text(encoding='utf-8',errors='replace'))
    say(f'{label} : code {result.returncode}')
    if result.returncode:
        raise RuntimeError(f'{label} échoué (code {result.returncode}). Ancien EXE conservé.')
    if not report.is_file() or 'Autotest terminé : code 0' not in report.read_text(encoding='utf-8',errors='replace'):
        raise RuntimeError('Rapport positif de l’autotest absent. Ancien EXE conservé.')


def parallel_preflight_enabled():
    import os as host_os
    return host_os.environ.get('ORBIT_SETUP_SERIAL')!='1' and (host_os.cpu_count() or 1)>=8


def preflight(root, python, work, tracker, log):
    """Independent isolated subprocesses; preserve both gates and log order."""
    def tests():
        run_stage('Tests automatisés', [python, root / 'scripts' / 'run_tests.py', '--parallel', '--quiet'], log, root)

    def source(target, output=print):
        run_selftest(work / 'source.probe', target, command=[python, root / 'app.py'],
                     label='Autotest sources', output=output)

    concurrent = parallel_preflight_enabled()
    setup_cache.flag(log,'preflight_parallel',concurrent)
    tracker.measurements['preflight_parallel']=int(concurrent)
    if not concurrent:
        with tracker.stage(2): tests()
        with tracker.stage(3): source(log)
        tracker.measurements['build_source_probe_wall_s']=tracker.measurements['3']
        return
    # The source probe creates its own temporary profile. Unit workers create
    # separate profiles as well. Never mix their stdout in the ODK parser.
    buffer=io.StringIO()
    def isolated_source():
        started=time.monotonic()
        try: source(buffer,output=None)
        finally:
            tracker.measurements['build_source_probe_wall_s']=round(time.monotonic()-started,3)
            buffer.write(f"ODK_SOURCE_PROBE_WALL {tracker.measurements['build_source_probe_wall_s']:.3f}\n")
    with ThreadPoolExecutor(max_workers=1) as pool:
        future=pool.submit(isolated_source)
        with tracker.stage(2): tests()
        with tracker.stage(3):
            try: future.result()
            finally:
                text=buffer.getvalue(); log.write(text); log.flush()
                print(text,end='',flush=True)


def build(log, root=ROOT, *, progress_path=None):
    if os.name != 'nt':
        raise RuntimeError('La compilation de ORBIT.exe nécessite Windows.')
    if sys.version_info < (3, 11):
        raise RuntimeError('Python 3.11 ou supérieur est nécessaire pour compiler.')
    tracker = BuildProgress(progress_path, timings=True, timing_log=log)
    initial = (source_hash(root), harness_hash(root))
    venv = root / '.build-venv'
    python = venv / 'Scripts' / 'python.exe'
    with tracker.stage(0):
        if not python.is_file():
            run_stage('Création de l’environnement isolé', [sys.executable, '-m', 'venv', venv], log, root)
    with tracker.stage(1):
        inventory = setup_cache.dependencies(python, root, log, run_stage, measurements=tracker.measurements)
    icon = root / 'orbit' / 'assets' / 'orbit.ico'
    # Always a fresh candidate and source self-test report.
    work = new_workspace(root)
    dist = work / 'dist'
    preflight(root, python, work, tracker, log)
    with tracker.stage(4):
        key = setup_cache.cache_key(root, inventory)
        cache, reused = setup_cache.begin_cache(root, key)
        setup_cache.flag(log,'pyinstaller_cache_reused',reused)
        tracker.measurements['pyinstaller_cache_reused']=int(reused)
        spec, intermediate, analysis_reused = setup_cache.build_paths(cache, initial[0])
        setup_cache.flag(log,'analysis_cache_reused',analysis_reused)
        tracker.measurements['analysis_cache_reused']=int(analysis_reused)
        run_stage('Compilation PyInstaller', [python, '-m', 'PyInstaller', '--noconfirm', '--noupx',
            '--onefile', '--windowed', '--name', 'ORBIT', '--icon', icon,
            '--add-data', f'{icon.parent}{os.pathsep}orbit/assets', '--specpath', spec,
            '--workpath', intermediate, '--distpath', dist,
            '--hidden-import=win32gui', '--hidden-import=win32process', '--hidden-import=win32evtlog',
            '--hidden-import=win32timezone', '--hidden-import=win32com.client',
            '--hidden-import=pythoncom', '--hidden-import=pywintypes',
            '--collect-submodules', 'win32com', root / 'app.py'], log, root,
            extra_env={'PYINSTALLER_CONFIG_DIR': str(cache)})
        candidate = dist / 'ORBIT.exe'
        if not is_windows_executable(candidate):
            raise RuntimeError('ORBIT.exe absent ou signature PE invalide après compilation.')
    with tracker.stage(5):
        run_selftest(candidate, log)
    with tracker.stage(6):
        if initial != (source_hash(root), harness_hash(root)):
            raise RuntimeError('Sources ou tests modifiés pendant le build. Ancien EXE conservé.')
        log.write(f"SHA-256 : {executable_sha256(candidate)}\n"); log.flush()
        # L’ancien EXE reste intact jusqu’à cette étape. Si verrouillé, erreur explicite.
        try:
            os.replace(candidate, root / 'ORBIT.exe')
        except PermissionError as exc:
            raise RuntimeError('Impossible de remplacer ORBIT.exe. Quittez complètement O.R.B.I.T. dans la zone de notification et réessayez.') from exc
        message = f'REUSSITE : {root / "ORBIT.exe"} ({(root / "ORBIT.exe").stat().st_size} octets)'
        print(message, flush=True)
        log.write(message + '\n')
        try: setup_cache.finish_cache(root, key, cache)
        except OSError: print('Cache non sauvegardé ; prochain build sans réutilisation.',flush=True)
    tracker.finish()
    return 0


def main(root=ROOT):
    # Acquire before opening/truncating the shared log, even outside ODK.
    try:
        with build_lock(root):
            with (root / 'BUILD_LOG.txt').open('w', encoding='utf-8') as log:
                log.write(f'O.R.B.I.T. — build Windows\nPython : {sys.version}\nSystème : {platform.platform()}\n')
                log.flush()
                try:
                    progress_path = os.environ.get("ORBIT_BUILD_PROGRESS")
                    return build(log, root, progress_path=Path(progress_path) if progress_path else None)
                except Exception:
                    details = traceback.format_exc()
                    log.write(details); log.flush()
                    print(details, file=sys.stderr, flush=True)
                    return 1
    except (OSError, RuntimeError) as exc:
        print(f'Compilation refusée : {exc}', file=sys.stderr, flush=True)
        return 1


if __name__ == '__main__':
    sys.exit(main())
