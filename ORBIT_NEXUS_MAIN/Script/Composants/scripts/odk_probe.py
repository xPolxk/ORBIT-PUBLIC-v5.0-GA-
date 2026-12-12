"""Probes ODK, exclusively on owned synthetic data, run in a separate process."""
import argparse
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def require(value):
    if not value:
        raise RuntimeError('Invariant ODK non satisfait')


def memory_bytes():
    """Working set on Windows, resident size on Linux. Only this process."""
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        class Counters(ctypes.Structure):
            _fields_ = [('cb', wintypes.DWORD), ('PageFaultCount', wintypes.DWORD)] + [
                (name, ctypes.c_size_t) for name in ('PeakWorkingSetSize', 'WorkingSetSize',
                'QuotaPeakPagedPoolUsage', 'QuotaPagedPoolUsage', 'QuotaPeakNonPagedPoolUsage',
                'QuotaNonPagedPoolUsage', 'PagefileUsage', 'PeakPagefileUsage')]
        kernel = ctypes.WinDLL('kernel32'); kernel.GetCurrentProcess.restype = wintypes.HANDLE
        api = ctypes.WinDLL('psapi').GetProcessMemoryInfo
        api.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
        c = Counters(); c.cb = ctypes.sizeof(c)
        return int(c.WorkingSetSize) if api(kernel.GetCurrentProcess(), ctypes.byref(c), c.cb) else None
    if sys.platform.startswith('linux'):
        try:
            return int(Path('/proc/self/statm').read_text().split()[1]) * os.sysconf('SC_PAGE_SIZE')
        except (OSError, ValueError, IndexError):
            pass
    return None


def wal_probe(work):
    """Exercise the actual local eligibility guard, WAL snapshot and copies.

    This is called only on the isolated ODK database, never on a real profile.
    """
    from orbit.core import storage
    from orbit.core.db import connection
    from unittest.mock import patch
    db = storage.DB_PATH
    if not storage.wal_eligible(db):
        return 0
    before = storage.backup_info(db)[0]
    require(storage.configure_wal(db, True) == 'wal')
    try:
        with connection(db, readonly=True) as reader:
            reader.execute('BEGIN')
            require(reader.execute('SELECT count(*) FROM events').fetchone()[0] == before)
            with connection(db, timeout=1) as writer:
                writer.execute('INSERT INTO events(shortcut_path,event_time,source) VALUES(?,?,?)',
                               ('odk-wal-synthetic',1,'ODK-synthetic'))
            # Reader retains its old snapshot while the writer has committed.
            require(reader.execute('SELECT count(*) FROM events').fetchone()[0] == before)
            backup=storage.backup_to(work/'wal-backup.db')
            require(storage.backup_info(backup)[0] == before+1)
            with connection(backup, readonly=True) as con:
                require(con.execute('PRAGMA journal_mode').fetchone()[0] == 'delete')
        require(storage.backup_info(db)[0] == before+1)
    finally:
        require(storage.configure_wal(db, False) == 'delete')
    # Restore to a new location, retaining both source files.
    # Globals/config belong to the isolated ODK workspace only.
    with patch.object(storage,'DB_PATH',db), patch.object(storage,'CONFIG_PATH',work/'wal-restore-settings.json'):
        restored=storage.restore_backup(backup,work/'wal-restored')
        require(storage.backup_info(restored) == storage.backup_info(backup))
        require(storage.backup_info(db)[0] == before+1)
    return 1


def junction_probe(work):
    """A real Windows directory junction; no symlink privilege required."""
    import _winapi
    from orbit.collectors import details, sources
    if not hasattr(_winapi,'CreateJunction'):
        return 0
    target=work/'junction-target'; target.mkdir()
    marker=target/'marker.txt'; marker.write_text('ODK',encoding='utf-8')
    junction=work/'junction-alias'
    _winapi.CreateJunction(str(target),str(junction))
    try:
        try:
            details.checked_local(junction/'marker.txt')
        except ValueError:
            pass
        else:
            raise RuntimeError('Point de jonction non refusé')
        require(not sources.local_non_redirected_path(junction/'marker.txt'))
        require(marker.read_text(encoding='utf-8') == 'ODK')
    finally:
        # Remove the junction itself, never recurse into its target.
        os.rmdir(junction)
    require(marker.is_file())
    return 1


def volume_fixture_probe(target):
    from orbit.core import volume_probe
    from orbit.core.privacy import Rules
    original=target.read_bytes()
    result=volume_probe.inspect_current(str(target),Rules())
    require(result['target']=='Fichier' and result['size']==len(original))
    require(result['root']==str(target)[:3].upper() and bool(result['guid']))
    require(target.read_bytes()==original)
    return 1


def native(work):
    require(os.name == 'nt')
    import pythoncom
    import win32gui
    import win32process
    import win32com.client
    from orbit.collectors import sources, details, live
    from orbit.core import storage, com_lane
    from orbit.core.session_guard import desktop_observable
    from orbit.core.db import connection
    from PySide6.QtWidgets import QApplication, QWidget
    app = QApplication(['ODK-native'])
    window = QWidget(); hwnd = int(window.winId())
    require(win32gui.IsWindow(hwnd) and win32process.GetWindowThreadProcessId(hwnd)[1] == os.getpid())
    created=live.process_creation(os.getpid())
    require(created is not None)
    require(live.window_present(live.Observation(hwnd, os.getpid(), 'synthetic.exe',created=created)) is True)
    require(live.window_present(live.Observation(hwnd, os.getpid(), 'synthetic.exe',created=created+1)) is False)
    critical = details.windows_critical(os.getpid())
    recent = work / 'recent'; recent.mkdir()
    target = work / 'synthetic.txt'; target.write_text('ODK', encoding='utf-8')
    pythoncom.CoInitialize()
    try:
        shortcut = win32com.client.Dispatch('WScript.Shell').CreateShortcut(str(recent / 'synthetic.lnk'))
        shortcut.TargetPath = str(target); shortcut.Save(); del shortcut
        storage.ensure_db(); sources.recent_directory = lambda: recent
        resolved=com_lane.resolve_shortcut(recent/'synthetic.lnk',timeout=3)
        require(resolved.state=='ok' and resolved.value.casefold()==str(target).casefold())
        require(sources.scan_recent_lnk(storage.DB_PATH) == 1)
        require(sources.scan_recent_lnk(storage.DB_PATH) == 0)
        with connection(storage.DB_PATH) as con:
            require(con.execute('SELECT target_path FROM events').fetchone()[0].casefold() == str(target).casefold())
    finally:
        pythoncom.CoUninitialize(); window.close(); app.processEvents()
    from orbit.selftest import probe_jump_list_fixture
    jump=probe_jump_list_fixture(work)
    volume=volume_fixture_probe(target)
    return {'jump_list_probe':jump,'volume_fixture_probe':volume,
            'native_window': 1, 'shortcut_import': 1, 'critical_api_available': int(critical is not None),
            'com_lane_probe':1,'wal_probe':wal_probe(work),'junction_probe':junction_probe(work),
            'process_identity_probe':1,'session_observable_probe':int(desktop_observable())}


def endurance(work, seconds):
    """Real wall-clock duration, serial worker and SQLite; not a full live ORBIT session."""
    from orbit.core.worker import SerialWorker
    from orbit.core.db import connection
    db = work / 'endurance.db'
    with connection(db) as con:
        con.execute('CREATE TABLE samples (id INTEGER PRIMARY KEY)')
    def insert(n):
        with connection(db) as con:
            con.execute('INSERT INTO samples VALUES (?)', (n,))
    worker = SerialWorker(); start = time.monotonic(); cpu = time.process_time()
    count = 0; max_latency = 0; previous_tick = None; max_gap = 0.; peak = memory_bytes(); initial = peak; minimum = initial; memory_samples = int(initial is not None)
    try:
        while time.monotonic()-start < seconds:
            tick = time.monotonic()
            if previous_tick is not None: max_gap=max(max_gap,tick-previous_tick)
            previous_tick=tick
            require(worker.submit('synthetic', lambda n=count: insert(n)))
            while True:
                result = worker.poll()
                if result is not None:
                    require(result.error is None); break
                require(time.monotonic()-tick < 15); time.sleep(.01)
            count += 1; max_latency = max(max_latency, time.monotonic()-tick)
            mem = memory_bytes()
            if mem is not None:
                peak = max(peak or 0, mem)
                minimum = mem if minimum is None else min(minimum,mem)
                memory_samples += 1
            time.sleep(max(0, min(1-(time.monotonic()-tick), seconds-(time.monotonic()-start))))
    finally:
        require(worker.close(2))
    elapsed = time.monotonic()-start
    if previous_tick is not None: max_gap=max(max_gap,time.monotonic()-previous_tick)
    with connection(db) as con:
        require(con.execute('PRAGMA quick_check').fetchall() == [('ok',)])
        require(con.execute('SELECT count(*) FROM samples').fetchone()[0] == count)
    metrics = {'wall_seconds': round(elapsed, 3), 'samples': count,
               'max_latency_ms': round(max_latency*1000, 3), 'cpu_seconds': round(time.process_time()-cpu, 3)}
    metrics['worker_cpu_mean_pct']=round(min(100.,100*metrics['cpu_seconds']/max(elapsed,.001)/max(1,os.cpu_count() or 1)),3)
    metrics['observation_coverage_pct']=round(min(100.,100*count/seconds),3)
    metrics['max_sample_gap_s']=round(max_gap,3)
    final=memory_bytes()
    if final is not None:
        peak=max(peak or 0,final)
        minimum=final if minimum is None else min(minimum,final)
        memory_samples+=1
        metrics['rss_final_mib']=round(final/1048576,3)
    metrics['rss_samples']=memory_samples
    if minimum is not None: metrics['rss_min_mib']=round(minimum/1048576,3)
    if final is not None and initial is not None: metrics['rss_growth_mib']=round(max(0,final-initial)/1048576,3)
    if initial is not None: metrics['rss_initial_mib'] = round(initial/1048576, 3)
    if peak is not None: metrics['rss_peak_mib'] = round(peak/1048576, 3)
    return metrics


def main():
    p = argparse.ArgumentParser(); p.add_argument('kind', choices=['native','endurance'])
    p.add_argument('workspace', type=Path); p.add_argument('--seconds', type=int, default=10)
    args = p.parse_args(); require(1 <= args.seconds <= 259200)
    work = args.workspace.resolve(); require(work.is_dir())
    # The parent creates this isolated, empty workspace; never use the real profile.
    for key in ('APPDATA','LOCALAPPDATA'):
        path = work / key; path.mkdir(); os.environ[key] = str(path)
    os.environ['QT_QPA_PLATFORM'] = 'windows' if args.kind == 'native' else 'offscreen'; sys.path.insert(0, str(ROOT))
    try:
        result = native(work) if args.kind == 'native' else endurance(work,args.seconds)
        print('ODK_METRICS ' + json.dumps(result, allow_nan=False), flush=True)
    finally:
        import logging
        logger = logging.getLogger('WindowsActivityExplorer.sources')
        for handler in list(logger.handlers): logger.removeHandler(handler); handler.close()
    return 0

if __name__ == '__main__': sys.exit(main())
