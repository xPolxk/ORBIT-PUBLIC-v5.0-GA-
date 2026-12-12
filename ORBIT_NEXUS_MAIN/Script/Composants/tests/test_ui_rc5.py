"""RC5: native glass request/rollback, contrast and opaque fallback contracts."""
import ctypes
import unittest
from itertools import product
from types import SimpleNamespace
from unittest.mock import Mock, patch
from tests import qt_stubs
from orbit.ui import native_glass as native, theme


class DwmDouble:
    def __init__(self, backdrops=(), extensions=()):
        self.backdrops=iter(backdrops); self.extensions=iter(extensions); self.calls=[]
    def DwmSetWindowAttribute(self, hwnd, attr, pointer, size):
        self.calls.append(('attr',hwnd,attr,ctypes.cast(pointer,ctypes.POINTER(ctypes.c_int)).contents.value,size))
        value=next(self.backdrops,0)
        if isinstance(value,Exception): raise value
        return value
    def DwmExtendFrameIntoClientArea(self,hwnd,pointer):
        m=ctypes.cast(pointer,ctypes.POINTER(native.Margins)).contents
        self.calls.append(('frame',hwnd,m.left,m.right,m.top,m.bottom))
        value=next(self.extensions,0)
        if isinstance(value,Exception): raise value
        return value


class NativeGlassTests(unittest.TestCase):
    def test_enable_uses_documented_acrylic_and_full_frame(self):
        dwm=DwmDouble(); self.assertTrue(native.configure(dwm,123,True))
        self.assertEqual(dwm.calls,[('attr',123,38,3,4),('frame',123,-1,-1,-1,-1)])
    def test_failed_frame_rolls_back_both(self):
        dwm=DwmDouble(extensions=(-1,0)); self.assertFalse(native.configure(dwm,123,True))
        self.assertEqual(dwm.calls[-2:],[('attr',123,38,1,4),('frame',123,0,0,0,0)])
    def test_failed_attribute_still_clears(self):
        dwm=DwmDouble(backdrops=(OSError(),0)); self.assertFalse(native.configure(dwm,123,True))
        self.assertEqual(dwm.calls[-2:],[('attr',123,38,1,4),('frame',123,0,0,0,0)])
    def test_disable_reset_even_if_attribute_fails(self):
        dwm=DwmDouble(backdrops=(-1,)); self.assertFalse(native.configure(dwm,123,False))
        self.assertEqual(dwm.calls[-1],('frame',123,0,0,0,0))
        self.assertTrue(native.configure(DwmDouble(),123,False))
    def test_offscreen_and_old_windows_never_create_hwnd(self):
        w=Mock(); app=Mock(); app.platformName.return_value='offscreen'
        with patch.object(native.sys,'platform','win32'),patch.object(native.sys,'getwindowsversion',return_value=SimpleNamespace(build=26300),create=True):
            self.assertEqual(native.apply(w,True,app),'unsupported')
        app.platformName.return_value='windows'
        with patch.object(native.sys,'platform','win32'),patch.object(native.sys,'getwindowsversion',return_value=SimpleNamespace(build=22000),create=True):
            self.assertEqual(native.apply(w,True,app),'unsupported')
        w.winId.assert_not_called()
    def test_non_windows_no_native_api(self):
        w=Mock(); app=Mock()
        with patch.object(native.sys,'platform','linux'):
            self.assertEqual(native.apply(w,True,app),'unsupported')
            self.assertEqual(native.apply(w,False,app),'disabled')
        w.winId.assert_not_called()
    def test_opaque_fallback_and_native_selectors(self):
        g=theme.Glass(True,'#360832',65); c=theme.colors_for(glass=g)
        off=theme.palette_style(c,g); on=theme.palette_style(c,g,native=True)
        self.assertNotIn('QWidget#OrbitRoot',off)
        self.assertIn('QWidget#OrbitRoot',on)
        self.assertIn('QWidget#OrbitRoot { background: rgba(',on)
        self.assertIn('QFrame#Sidebar, QWidget#HistoryPage { background: transparent; }',on)
        for selector,color in [('QTreeWidget',c['base']),('QFrame#StatCard',c['panel'])]:
            self.assertIn(selector+' { background: '+color,on)
        self.assertEqual(theme.palette_style(c,theme.Glass()),theme.palette_style(c,theme.Glass(),native=True))
    def test_native_scrim_contrast(self):
        for mode,tint,strength in product(('dark','light'),('#ffffff','#000000','#ff0000','#8660b5','#00ff00','#484b50'),(0,45,100)):
            c=theme.colors_for(theme.Appearance(mode),glass=theme.Glass(True,tint,strength))
            a=theme.native_opacity(c); self.assertTrue(160<=a<=255)
            for bg,fg in product(('#000000','#ffffff'),('text','subtle','section')):
                self.assertGreaterEqual(theme.contrast(c[fg],theme.mix(bg,c['sidebar'],a/255)),4.5,(mode,tint,strength,fg,a))
    def test_settings_style_does_not_change_default_buttons(self):
        s=theme.style_for()
        self.assertIn('QLabel#SettingTitle { font-weight: 600; }',s)
        self.assertIn('QPushButton#SettingAction:disabled',s)
        self.assertIn('QPushButton#SettingAction:focus',s)
