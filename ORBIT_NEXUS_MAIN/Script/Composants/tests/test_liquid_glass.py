"""BIS 1.1: accent-policy ABI, opt-in and opaque fallback; no native visual proof."""
import ctypes as C
import unittest
from itertools import product
from types import SimpleNamespace
from unittest.mock import Mock, patch
from tests import qt_stubs
from orbit.ui import liquid_glass as native, theme


class GlassContracts(unittest.TestCase):
    def test_accent_policy_payload_and_disable(self):
        calls=[]
        def fn(hwnd,ptr):
            d=C.cast(ptr,C.POINTER(native.CompositionData)).contents
            p=C.cast(d.data,C.POINTER(native.AccentPolicy)).contents
            calls.append((hwnd,d.attribute,d.size,p.state,p.color))
            return 1
        for state in (4,3,0): self.assertTrue(native.configure(fn,123,state,'#123456'))
        self.assertEqual(calls,[(123,19,16,4,0x14563412),(123,19,16,3,0x14563412),(123,19,16,0,0)])
        self.assertFalse(native.configure(fn,123,9,'#123456'))
        self.assertFalse(native.configure(fn,0,4,'#123456'))

    def test_supported_checks_platform_build_and_escape(self):
        app=Mock(); app.platformName.return_value='windows'
        with patch.object(native.sys,'platform','win32'),patch.object(native.sys,'getwindowsversion',return_value=SimpleNamespace(build=26300),create=True),patch.dict(native.os.environ,{'ORBIT_DISABLE_LIQUID_GLASS':'0'}):
            self.assertTrue(native.supported(app))
            with patch.dict(native.os.environ,{'ORBIT_DISABLE_LIQUID_GLASS':'1'}): self.assertFalse(native.supported(app))
            app.platformName.return_value='offscreen'; self.assertFalse(native.supported(app))
        with patch.object(native.sys,'platform','linux'): self.assertFalse(native.supported(app))

    def test_no_hwnd_before_restart_or_show(self):
        win=Mock(); app=Mock(); glass=theme.Glass(True)
        with patch.object(native,'supported',return_value=True):
            self.assertEqual(native.apply(win,app,glass,prepared=False,shown=True),'restart')
            self.assertEqual(native.apply(win,app,glass,prepared=True,shown=False),'pending')
            self.assertEqual(native.apply(win,app,theme.Glass(),prepared=False,shown=True),'disabled')
        win.winId.assert_not_called()

    def test_reject_clears_and_disables_native_style(self):
        win=SimpleNamespace(winId=lambda:123)
        with patch.object(native,'supported',return_value=True),patch.object(native,'request',return_value=False) as call:
            self.assertEqual(native.apply(win,None,theme.Glass(True),prepared=True,shown=True),'failed')
            self.assertEqual([x.args[1] for x in call.call_args_list],[4,0])
            self.assertIsNone(win._liquid_request_key)

    def test_switch_renderer_clear_and_skip_redundant_density_requests(self):
        win=SimpleNamespace(winId=lambda:123)
        with patch.object(native,'supported',return_value=True),patch.object(native,'request',return_value=True) as call:
            for glass in (theme.Glass(True),theme.Glass(True,strength=80),theme.Glass(True,renderer='blur')):
                self.assertEqual(native.apply(win,None,glass,prepared=True,shown=True),'requested')
            self.assertEqual(native.apply(win,None,theme.Glass(),prepared=True,shown=True),'disabled')
            self.assertEqual([x.args[1] for x in call.call_args_list],[4,3,0])

    def test_new_preferences_and_renderer_roundtrip(self):
        self.assertNotEqual(theme.GLASS_KEY,'workspace/glass_v1')
        glass=theme.Glass(True,'#360832',10,'blur')
        self.assertEqual(theme.Glass.parse(glass.serialize()),glass)
        self.assertEqual(theme.Glass.parse('1:#360832:10'),theme.Glass(True,'#360832',10))
        self.assertEqual(theme.Glass.parse('1:#360832:10:unknown'),theme.Glass())

    def test_density_changes_safe_scrim_and_keeps_other_tables_opaque(self):
        for mode,tint in product(('dark','light'),('#360832','#ffffff','#000000','#ff0000')):
            a=theme.Appearance(mode); low=theme.Glass(True,tint,0); high=theme.Glass(True,tint,100)
            c=theme.colors_for(a,glass=low); d=theme.colors_for(a,glass=high)
            on=theme.palette_style(c,low,native=True); opaque=theme.palette_style(d,high,native=True)
            self.assertIn('QWidget#LiquidWorkspace',on)
            self.assertIn(', 255)',opaque)
            self.assertIn('QTreeWidget { background: '+c['base'],on)
            self.assertIn('QTreeWidget#HistoryTree { background: rgba(',on)
            self.assertNotIn('QWidget#OrbitRoot',theme.palette_style(c,low,native=False))
            self.assertLessEqual(theme.native_opacity(c),255)

    def test_native_labels_keep_contrast_on_extreme_backdrops(self):
        for mode,tint,strength in product(('dark','light'),('#360832','#ffffff','#000000','#ff0000','#00ff00'),(0,45,100)):
            original=theme.colors_for(theme.Appearance(mode),glass=theme.Glass(True,tint,strength))
            c=theme.native_palette(original); alpha=theme.native_opacity(c)
            for fg,bg in product(('text','subtle','section'),('#000000','#ffffff')):
                self.assertGreaterEqual(theme.contrast(c[fg],theme.mix(bg,c['sidebar'],alpha/255)),4.5)
            self.assertEqual(c['base'],original['base'])
            self.assertEqual(c['panel'],original['panel'])

    def test_disabled_or_safe_mode_never_sets_window_flags(self):
        win=Mock()
        with patch.object(native,'supported',return_value=True): self.assertFalse(native.prepare(win,None,theme.Glass()))
        with patch.object(native,'supported',return_value=False): self.assertFalse(native.prepare(win,None,theme.Glass(True)))
        win.setWindowFlags.assert_not_called(); win.winId.assert_not_called()

    def test_clear_mode_disables_blur_and_caches_request(self):
        win=SimpleNamespace(winId=lambda:123)
        clear=theme.Glass(True,'#360832',0,'clear')
        self.assertEqual(theme.Glass.parse(clear.serialize()),clear)
        with patch.object(native,'supported',return_value=True),patch.object(native,'request',return_value=True) as call:
            for value in (theme.Glass(True),clear,clear,theme.Glass(True,renderer='blur')):
                self.assertEqual(native.apply(win,None,value,prepared=True,shown=True),'opaque' if value.renderer=='clear' else 'requested')
            self.assertEqual([x.args[1] for x in call.call_args_list],[4,0,3])

    def test_zero_density_keeps_full_input_surface_and_controls_have_scrim(self):
        import re
        for mode in ('dark','light'):
            glass=theme.Glass(True,'#8660b5',0,'blur')
            palette=theme.native_palette(theme.colors_for(theme.Appearance(mode),glass=glass))
            style=theme.palette_style(palette,glass,native=True)
            self.assertIn('QWidget#OrbitRoot { background: '+theme.rgba_color(palette['sidebar'],theme.root_opacity(palette,glass)),style)
            self.assertGreaterEqual(theme.root_opacity(palette,glass),160)
            self.assertIn('QFrame#Sidebar, QWidget#HistoryPage { background: transparent; }',style)
            for selector in ('QWidget#SettingRow','QFrame#StatCard','QWidget#LiquidTitleBar'):
                hits=re.findall(re.escape(selector)+r' \{ background: rgba\(\d+, \d+, \d+, (\d+)\);',style)
                self.assertTrue(hits,selector)
                self.assertGreaterEqual(int(hits[-1]),32)
            self.assertIn('QTreeWidget { background: '+palette['base'],style)
            self.assertNotIn('QWidget#OrbitRoot',theme.palette_style(palette,glass,native=False))

    def test_material_opacity_monotonic_and_contrast(self):
        for mode in ('dark','light'):
            c=theme.native_palette(theme.colors_for(theme.Appearance(mode)))
            roles=('text','subtle','section')
            values=[theme.surface_opacity(c,c['panel'],roles,d) for d in (0,25,50,100)]
            self.assertEqual(values,sorted(values)); self.assertEqual(values[-1],255)
            for bg,fg in product(('#000000','#ffffff'),roles):
                self.assertGreaterEqual(theme.contrast(c[fg],theme.mix(bg,c['panel'],values[0]/255)),4.5)

    def test_drag_origin_uses_global_delta_without_accumulation(self):
        # QPoint-like scalar coordinate arithmetic, including negative monitor origin.
        self.assertEqual(native.drag_target(-800,100,170),-730)
        self.assertEqual(native.drag_target(-800,100,100),-800)
        self.assertEqual(native.drag_target(-800,100,70),-830)

    def test_clear_rejection_keeps_opaque_fallback(self):
        win=SimpleNamespace(winId=lambda:123)
        with patch.object(native,'supported',return_value=True),patch.object(native,'request',return_value=False):
            self.assertEqual(native.apply(win,None,theme.Glass(True,renderer='clear'),prepared=True,shown=True),'failed')

    def test_glass_sidebar_switch_avoids_animation(self):
        from orbit.ui.workspace import WorkspaceMixin
        win=SimpleNamespace(_liquid_prepared=True,_glass=theme.Glass(True),render_sidebar_mode=Mock(),_sidebar_scroll=Mock())
        WorkspaceMixin.set_sidebar_mode(win,True)
        win.render_sidebar_mode.assert_called_once_with(True)
        win._sidebar_scroll.setFixedWidth.assert_called_once_with(64)

    def test_input_floor_monotonic_and_never_zero(self):
        values=[theme.input_safe_opacity(d) for d in range(101)]
        self.assertEqual(values[0],24)
        self.assertEqual(values[-1],255)
        self.assertEqual(values,sorted(values))

    def test_clear_prepares_rounded_layered_window(self):
        win=Mock(); win.windowFlags.return_value=0; glass=theme.Glass(True,renderer='clear')
        import PySide6.QtCore as core
        fake_qt=SimpleNamespace(WindowType=SimpleNamespace(FramelessWindowHint=1),WidgetAttribute=SimpleNamespace(WA_TranslucentBackground=2,WA_NoSystemBackground=3))
        with patch.object(native,'supported',return_value=True),patch.object(core,'Qt',fake_qt):
            self.assertTrue(native.prepare(win,None,glass))
            self.assertEqual(native.apply(win,None,glass,prepared=False,shown=True),'opaque')
        win.setWindowFlags.assert_called_once(); win.winId.assert_not_called()

    def test_system_move_success_refusal_and_exception(self):
        win=Mock(); handle=win.windowHandle.return_value
        handle.startSystemMove.return_value=True
        self.assertTrue(native.start_system_move(win))
        handle.startSystemMove.return_value=False
        self.assertFalse(native.start_system_move(win))
        handle.startSystemMove.side_effect=RuntimeError('unsupported')
        self.assertFalse(native.start_system_move(win))
        win.windowHandle.return_value=None
        self.assertFalse(native.start_system_move(win))

    def test_native_material_skips_simulated_gradient(self):
        glass=theme.Glass(True,renderer='blur')
        palette=theme.colors_for(glass=glass)
        self.assertNotIn('qlineargradient',theme.palette_style(palette,glass,native=True))
        self.assertIn('qlineargradient',theme.palette_style(palette,glass,native=False))


class CaptionContracts(unittest.TestCase):
    def test_caption_glyphs_are_bounded_and_distinct(self):
        glyphs=[native.caption_segments(role,maximized) for role,maximized in
                [('minimize',False),('maximize',False),('maximize',True),('close',False)]]
        self.assertEqual(len(set(glyphs)),4)
        self.assertEqual([len(g) for g in glyphs],[1,4,8,2])
        for glyph in glyphs:
            for segment in glyph:
                self.assertEqual(len(segment),4)
                self.assertTrue(all(-5<=coord<=5 for coord in segment))
        with self.assertRaises(ValueError): native.caption_segments('invalid')

    def test_caption_material_no_card_chrome_and_red_close(self):
        for mode,enabled in product(('dark','light'),(False,True)):
            glass=theme.Glass(enabled)
            c=theme.colors_for(theme.Appearance(mode),glass=glass)
            style=theme.palette_style(c,glass,native=enabled)
            self.assertIn('QWidget#LiquidTitleBar QPushButton { background: transparent; color: '+c['text']+'; border: 0; border-radius: 0; padding: 0; }',style)
            self.assertIn('QWidget#LiquidTitleBar QPushButton#LiquidClose:hover { background: #c42b1c; color: #ffffff; }',style)
            self.assertIn('QWidget#LiquidTitleBar QPushButton:focus { border: 1px solid '+c['focus']+'; }',style)
            self.assertEqual(style.count('QWidget#LiquidTitleBar QPushButton {'),1)

    def test_caption_close_hover_contrast(self):
        for bg in ('#c42b1c','#a4261a'):
            self.assertGreaterEqual(theme.contrast('#ffffff',bg),4.5)

    def test_titlebar_uses_arrow_not_move_cursor(self):
        import inspect
        source=inspect.getsource(native.add_titlebar)
        self.assertNotIn('SizeAllCursor',source)
        self.assertIn('start_system_move(window)',source)
        self.assertIn('Qt.FocusPolicy.TabFocus',source)
        self.assertIn('WindowStateChange',source)
