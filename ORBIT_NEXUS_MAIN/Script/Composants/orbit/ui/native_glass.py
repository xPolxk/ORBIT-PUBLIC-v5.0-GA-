"""Optional Windows 11 Desktop Acrylic via documented DWM calls only.
No capture, registry writes, elevation or global composition changes.
An accepted HRESULT is not proof that Qt exposes the backdrop visually.
"""
import ctypes
import sys

DWMWA_SYSTEMBACKDROP_TYPE = 38
DWMSBT_NONE = 1
DWMSBT_TRANSIENTWINDOW = 3


class Margins(ctypes.Structure):
    _fields_ = [('left', ctypes.c_int), ('right', ctypes.c_int),
                ('top', ctypes.c_int), ('bottom', ctypes.c_int)]


def configure(dwm, hwnd, enabled):
    """Set/clear the window-local backdrop. Roll back partial enable failure."""
    def backdrop(value):
        arg=ctypes.c_int(value)
        return dwm.DwmSetWindowAttribute(hwnd, DWMWA_SYSTEMBACKDROP_TYPE, ctypes.byref(arg), ctypes.sizeof(arg)) == 0
    def extend(value):
        margins=Margins(value,value,value,value)
        return dwm.DwmExtendFrameIntoClientArea(hwnd,ctypes.byref(margins)) == 0
    if enabled:
        try:
            if backdrop(DWMSBT_TRANSIENTWINDOW) and extend(-1):
                return True
        except (OSError,ValueError,TypeError,AttributeError,ctypes.ArgumentError):
            pass
    # Always attempt both rollback operations independently.
    try: clear=backdrop(DWMSBT_NONE)
    except (OSError,ValueError,TypeError,AttributeError,ctypes.ArgumentError): clear=False
    try: frame=extend(0)
    except (OSError,ValueError,TypeError,AttributeError,ctypes.ArgumentError): frame=False
    return not enabled and clear and frame


def apply(window, enabled, app):
    """Returns requested/unsupported/disabled/failed, not visual confirmation."""
    if sys.platform != 'win32':
        return 'unsupported' if enabled else 'disabled'
    try:
        if sys.getwindowsversion().build < 22621 or app.platformName() != 'windows':
            return 'unsupported' if enabled else 'disabled'
        if not enabled and not getattr(window,'_dwm_glass_attempted',False):
            return 'disabled'
        # Use the existing decorated window; do not make a layered/frameless window.
        from ctypes import wintypes
        dwm=ctypes.WinDLL('dwmapi')
        dwm.DwmSetWindowAttribute.argtypes=[wintypes.HWND,wintypes.DWORD,ctypes.c_void_p,wintypes.DWORD]
        dwm.DwmSetWindowAttribute.restype=ctypes.c_long
        dwm.DwmExtendFrameIntoClientArea.argtypes=[wintypes.HWND,ctypes.POINTER(Margins)]
        dwm.DwmExtendFrameIntoClientArea.restype=ctypes.c_long
        window._dwm_glass_attempted=True
        ok=configure(dwm,int(window.winId()),enabled)
        if not enabled and ok: window._dwm_glass_attempted=False
        return ('requested' if enabled else 'disabled') if ok else 'failed'
    except (OSError,RuntimeError,ValueError,TypeError,AttributeError,ctypes.ArgumentError):
        return 'failed'
