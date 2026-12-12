"""Bounded, read-only COM calls. A stuck apartment cannot hold the writer.

One active daemon and at most one quarantined native call per lane.
No backlog, no forceful thread termination.
Only immutable results may leave the apartment, never COM objects or DB writes.
"""
from dataclasses import dataclass
from threading import Event, Lock, Thread
import time


@dataclass(frozen=True)
class ReadResult:
    state: str
    value: str = ''


class ReadLane:
    def __init__(self, *, recovery_after=120, clock=None):
        self._lock = Lock()
        self._clock = clock or time.monotonic
        self._recovery_after = recovery_after
        self._active = None
        self._retired = None

    def snapshot(self):
        """Numeric health only; never expose paths, HWNDs or exception text."""
        with self._lock:
            return {'active': int(self._active is not None),
                    'quarantined': int(self._retired is not None)}

    def read(self, fn, timeout):
        if timeout <= 0 or not self._lock.acquire(blocking=False):
            return ReadResult('busy')
        done = Event()
        result = ReadResult('error')
        token = (done, self._clock())

        def run():
            nonlocal result
            try:
                value = fn()
                if isinstance(value, str):
                    result = ReadResult('ok', value)
            except Exception:
                pass  # Never export private COM exception payloads.
            finally:
                with self._lock:
                    if self._active is token:
                        self._active = None
                    if self._retired is token:
                        self._retired = None
                    done.set()

        try:
            if self._active is not None:
                if self._retired is not None or token[1]-self._active[1] < self._recovery_after:
                    return ReadResult('busy')
                self._retired, self._active = self._active, None
            self._active = token
            try:
                Thread(target=run, daemon=True, name='ORBIT-COM-read').start()
            except Exception:
                self._active = None
                return ReadResult('error')
        finally:
            self._lock.release()
        return result if done.wait(timeout) else ReadResult('timeout')


def in_apartment(fn):
    import pythoncom
    pythoncom.CoInitialize()
    try:
        return fn()
    finally:
        pythoncom.CoUninitialize()


def _shortcut(path):
    import win32com.client
    shell = shortcut = None
    try:
        shell = win32com.client.Dispatch('WScript.Shell')
        shortcut = shell.CreateShortcut(str(path))
        return str(shortcut.TargetPath or '')
    finally:
        shortcut = shell = None


def _folder(hwnd):
    import win32com.client
    shell = windows = window = document = folder = item = None
    try:
        shell = win32com.client.Dispatch('Shell.Application')
        windows = shell.Windows()
        for window in windows:
            try:
                if int(window.HWND) == hwnd:
                    document = window.Document
                    folder = document.Folder
                    item = folder.Self
                    return str(item.Path or '')
            except Exception:
                continue
        return ''
    finally:
        item = folder = document = window = windows = shell = None


# Separate lanes: a stuck shortcut must not disable live Explorer, or vice versa.
_SHORTCUTS = ReadLane()
_EXPLORER = ReadLane()


def resolve_shortcut(path, timeout=.5):
    return _SHORTCUTS.read(lambda: in_apartment(lambda: _shortcut(path)), timeout)


def resolve_folder(hwnd, timeout=.2):
    return _EXPLORER.read(lambda: in_apartment(lambda: _folder(hwnd)), timeout)


def lane_health():
    """Local diagnostic snapshot of the two COM lanes, no private data."""
    return {'shortcuts': _SHORTCUTS.snapshot(), 'explorer': _EXPLORER.snapshot()}


def health_text():
    health = lane_health()
    return 'Voies COM : ' + ' ; '.join(
        f"{label} : {health[key]['active']} active, {health[key]['quarantined']} en quarantaine"
        for key, label in (('shortcuts', 'Raccourcis'), ('explorer', 'Explorateur')))
