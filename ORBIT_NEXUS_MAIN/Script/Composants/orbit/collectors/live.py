"""Journal local volontaire : fenêtres au premier plan et dossiers Explorer.
Pas de hook clavier/souris, titres de fenêtres, URL, contenu ou captures.
"""
import os
import ntpath
import time
import uuid
from dataclasses import dataclass
from functools import lru_cache
from orbit.collectors import sources
from orbit.core.db import connection
from orbit.core import com_lane

SOURCE = 'Observation locale (session)'
APP = 'Fenêtre active'
BROWSER = 'Navigateur actif'
FOLDER = 'Dossier affiché'
APP_GONE = 'Fenêtre non retrouvée'
BROWSER_GONE = 'Fenêtre navigateur non retrouvée'
FOLDER_GONE = 'Fenêtre Explorer non retrouvée'
GONE = {APP: APP_GONE, BROWSER: BROWSER_GONE, FOLDER: FOLDER_GONE}
MAX_WINDOWS = 128
BROWSERS = {'chrome.exe','msedge.exe','firefox.exe','brave.exe','opera.exe','opera_gx.exe','vivaldi.exe','librewolf.exe','waterfox.exe','tor-browser.exe','zen.exe','chromium.exe','iexplore.exe'}

@dataclass(frozen=True)
class Observation:
    hwnd: int
    pid: int
    executable: str
    folder: str = ''
    created: int | None = None  # native FILETIME, internal identity only

    @property
    def category(self):
        if self.folder:
            return FOLDER
        return BROWSER if ntpath.basename(self.executable).casefold() in BROWSERS else APP

    @property
    def target(self):
        return self.folder or self.executable

    @property
    def name(self):
        return ntpath.basename(self.target.rstrip('\\/')) or self.target


def idle_seconds():
    """Only elapsed time since last input; never its content or type."""
    if os.name != 'nt':
        return None
    try:
        import ctypes
        from ctypes import wintypes
        class LastInput(ctypes.Structure):
            _fields_=[('cbSize',wintypes.UINT),('dwTime',wintypes.DWORD)]
        info=LastInput(ctypes.sizeof(LastInput),0)
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
            return None
        tick=ctypes.windll.kernel32.GetTickCount64
        tick.restype=ctypes.c_ulonglong
        return ((tick()-info.dwTime)&0xffffffff)/1000.0
    except (OSError,AttributeError):
        sources.logger.debug('Délai d’inactivité indisponible',exc_info=True)
        return None


def duration_allowed(minutes, idle_fn=idle_seconds):
    if not minutes:
        return True
    delay=idle_fn()
    return delay is not None and 0 <= delay < minutes*60


def foreground(*, on_unavailable=None):
    """Retourne une observation de la fenêtre active, ou None si non lisible."""
    if os.name != 'nt':
        return None
    import pywintypes
    try:
        return _foreground_windows()
    except (OSError, pywintypes.error):
        # Un HWND peut disparaître entre deux appels : observation inconnue.
        sources.logger.debug('Observation Windows devenue indisponible', exc_info=True)
        if on_unavailable is not None:
            on_unavailable()
        return None


def _creation_token(kernel, handle):
    import ctypes
    from ctypes import wintypes
    ft=wintypes.FILETIME
    kernel.GetProcessTimes.argtypes=[wintypes.HANDLE,*(ctypes.POINTER(ft) for _ in range(4))]
    kernel.GetProcessTimes.restype=wintypes.BOOL
    created,exited,kernel_time,user_time=(ft() for _ in range(4))
    if not kernel.GetProcessTimes(handle,ctypes.byref(created),ctypes.byref(exited),ctypes.byref(kernel_time),ctypes.byref(user_time)):
        return None
    value=(created.dwHighDateTime<<32)|created.dwLowDateTime
    return value or None


@lru_cache(maxsize=1)
def _kernel_library(loader):
    return loader('kernel32',use_last_error=True)


def process_creation(pid):
    """Identity token, never a launch event or a stored timestamp."""
    import ctypes
    from ctypes import wintypes
    kernel=_kernel_library(ctypes.WinDLL)
    kernel.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
    kernel.OpenProcess.restype=wintypes.HANDLE
    kernel.CloseHandle.argtypes=[wintypes.HANDLE]
    kernel.CloseHandle.restype=wintypes.BOOL
    handle=kernel.OpenProcess(0x1000,False,pid)
    if not handle: return None
    try: return _creation_token(kernel,handle)
    finally: kernel.CloseHandle(handle)


def _foreground_windows():
    import ctypes
    from ctypes import wintypes
    import win32gui
    import win32process
    hwnd = win32gui.GetForegroundWindow()
    if not hwnd:
        return None
    if win32gui.GetClassName(hwnd) in {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}:
        return None
    _, pid = win32process.GetWindowThreadProcessId(hwnd)
    if not pid or pid == os.getpid():
        return None
    kernel = _kernel_library(ctypes.WinDLL)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    kernel.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    handle = kernel.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        buf = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(buf))
        if not kernel.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return None
        exe = buf.value
        created = _creation_token(kernel,handle)
        if created is None: return None
    finally:
        kernel.CloseHandle(handle)
    folder = ''
    if ntpath.basename(exe).casefold() == 'explorer.exe':
        # Never retain a late folder result: the same HWND can switch tabs.
        if sources.HAS_WIN32COM:
            result = com_lane.resolve_folder(hwnd)
            if result.state == 'ok':
                folder = sources._absolute_target(result.value)
        # Unknown folder must not bypass a folder exclusion.
        if not folder and sources.EXCLUSIONS.folders:
            return None
    # La fenêtre a pu changer pendant la lecture COM.
    if win32gui.GetForegroundWindow() != hwnd or win32process.GetWindowThreadProcessId(hwnd)[1] != pid:
        return None
    if process_creation(pid) != created:
        return None
    if sources.EXCLUSIONS.excludes(exe) or (folder and sources.EXCLUSIONS.excludes(folder)):
        return None
    return Observation(hwnd, pid, exe, folder, created)


def window_present(observation):
    """False seulement si le HWND n’existe plus ou n’appartient plus au PID."""
    if os.name != 'nt':
        return None
    import win32gui
    import win32process
    try:
        if not win32gui.IsWindow(observation.hwnd):
            return False
        _, pid = win32process.GetWindowThreadProcessId(observation.hwnd)
        if not pid: return None
        if pid != observation.pid: return False
        if observation.created is None: return True  # legacy/synthetic observation
        token=process_creation(pid)
        return None if token is None else token==observation.created
    except Exception:
        return None


class Session:
    """Déduplique les observations successives; jamais de capture de saisie."""
    def __init__(self):
        self.previous = None
        self.seen = {}

    def observe(self, db_path, observation, stamp=None):
        if observation is not None and (sources.EXCLUSIONS.excludes(observation.executable) or (observation.folder and sources.EXCLUSIONS.excludes(observation.folder))):
            observation = None
        if observation is None:
            self.previous = None
            return 0
        if observation == self.previous:
            return 0
        stamp = time.time() if stamp is None else stamp
        note = ('Fenêtre au premier plan observée pendant la session. '
                'Ne prouve pas le lancement du logiciel ni l’ouverture d’un fichier.')
        if observation.folder:
            note = ('Dossier affiché par une fenêtre Explorer au premier plan. '
                    'Heure d’observation, pas heure certaine d’ouverture. Onglet actif non déterminable avec certitude.')
        with connection(db_path,existing=True) as con:
            con.execute(sources._INSERT_SQL, ('live:'+uuid.uuid4().hex, observation.target,
                observation.name, stamp, SOURCE, sources.REL_MEDIUM if observation.folder else sources.REL_HIGH, observation.category, note))
        self.previous = observation
        # Garde seulement un ensemble borné de fenêtres déjà vues au premier plan.
        key = (observation.hwnd, observation.pid, observation.created)
        self.seen.pop(key, None)
        self.seen[key] = observation
        while len(self.seen) > MAX_WINDOWS:
            self.seen.pop(next(iter(self.seen)))
        return 1

    def poll(self, db_path, observation, is_present=window_present, stamp=None):
        count = self.observe(db_path, observation, stamp)
        stamp = time.time() if stamp is None else stamp
        for key, old in list(self.seen.items()):
            if sources.EXCLUSIONS.excludes(old.executable) or (old.folder and sources.EXCLUSIONS.excludes(old.folder)):
                self.seen.pop(key, None)
                continue
            if is_present(old) is not False:
                continue
            note = ('Fenêtre précédemment observée au premier plan : son identifiant Windows '
                    'n’est plus associé au même processus. Cela suggère sa disparition, '
                    'pas nécessairement la fermeture du logiciel ou du document.')
            with connection(db_path,existing=True) as con:
                con.execute(sources._INSERT_SQL, ('live:'+uuid.uuid4().hex, old.target,
                    old.name, stamp, SOURCE, sources.REL_MEDIUM, GONE[old.category], note))
            self.seen.pop(key, None)
            if self.previous == old:
                self.previous = None
            count += 1
        return count
