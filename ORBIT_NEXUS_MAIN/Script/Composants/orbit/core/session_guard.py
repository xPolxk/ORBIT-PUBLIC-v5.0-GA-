"""Conservative current-session observation gate; no session names or IDs stored."""
import os
from functools import lru_cache


@lru_cache(maxsize=1)
def _libraries(loader):
    # Keep module handles alive and reuse them rather than loading DLLs twice
    # per foreground sample. Never cache a session state or desktop handle.
    return loader('wtsapi32',use_last_error=True), loader('user32',use_last_error=True)


def desktop_observable():
    """True only when the current session is active and input desktop is Default.

    False = unavailable, secure desktop, disconnected or unknown. Never switches
    desktop, changes permissions, or reads input contents. Sampling is not a
    notification stream: a transition between samples can still be missed.
    """
    if os.name != 'nt':
        return False
    try:
        import ctypes as c
        from ctypes import wintypes as w
        wts,user = _libraries(c.WinDLL)
        query = wts.WTSQuerySessionInformationW
        query.argtypes = [w.HANDLE, w.DWORD, c.c_int, c.POINTER(c.c_void_p), c.POINTER(w.DWORD)]
        query.restype = w.BOOL
        free = wts.WTSFreeMemory
        free.argtypes = [c.c_void_p]; free.restype = None
        data = c.c_void_p(); size = w.DWORD()
        # WTS_CURRENT_SESSION, WTSConnectState (8), WTSActive (0).
        ok = query(None, 0xffffffff, 8, c.byref(data), c.byref(size))
        try:
            if not ok or not data.value or size.value < c.sizeof(c.c_int):
                return False
            if c.cast(data, c.POINTER(c.c_int)).contents.value != 0:
                return False
        finally:
            if data.value: free(data)
        op = user.OpenInputDesktop; op.argtypes = [w.DWORD, w.BOOL, w.DWORD]; op.restype = w.HANDLE
        close = user.CloseDesktop; close.argtypes = [w.HANDLE]; close.restype = w.BOOL
        info = user.GetUserObjectInformationW
        info.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.DWORD, c.POINTER(w.DWORD)]; info.restype = w.BOOL
        handle = op(0, False, 0x0001)  # DESKTOP_READOBJECTS only
        if not handle: return False
        try:
            name = c.create_unicode_buffer(256); required = w.DWORD()
            return bool(info(handle, 2, c.cast(name, c.c_void_p), c.sizeof(name), c.byref(required)) and name.value.casefold() == 'default')
        finally:
            close(handle)
    except (OSError, AttributeError, ValueError):
        return False
