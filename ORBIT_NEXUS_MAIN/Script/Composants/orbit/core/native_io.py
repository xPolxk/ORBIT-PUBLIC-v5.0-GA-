"""Thread-local best-effort suppression of Windows critical-error dialogs.
Not a timeout or a cancellation mechanism. Never change process-wide policy.
"""
import ctypes
from contextlib import contextmanager
import os

FLAGS = 0x0001 | 0x8000


@contextmanager
def quiet_disk_errors(kernel=None):
    if kernel is None and os.name != 'nt':
        yield
        return
    try:
        k = kernel if kernel is not None else ctypes.windll.kernel32
        previous = ctypes.c_uint32(k.GetThreadErrorMode())
        saved = ctypes.c_uint32()
        if not k.SetThreadErrorMode(previous.value | FLAGS, ctypes.byref(saved)):
            raise OSError('Mode erreur thread indisponible.')
    except (AttributeError, OSError, TypeError, ValueError, ctypes.ArgumentError):
        # Fail closed for voluntary disk reads rather than risk a modal dialog.
        raise OSError('Protection de lecture disque indisponible.') from None
    try:
        yield
    finally:
        if not k.SetThreadErrorMode(saved.value, None):
            raise OSError('Restauration du mode erreur thread impossible.')
