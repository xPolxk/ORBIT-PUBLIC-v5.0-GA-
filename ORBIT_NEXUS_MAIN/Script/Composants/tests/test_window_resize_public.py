import unittest
from types import SimpleNamespace
from unittest.mock import patch, Mock
from tests import qt_stubs
from orbit.ui import liquid_glass, theme, window_resize as resize

class WindowFrameContracts(unittest.TestCase):
    def test_opaque_keeps_mask(self):
        win=SimpleNamespace()
        with patch.object(liquid_glass,'supported',return_value=True), patch.object(liquid_glass,'stop_native_blur',return_value=True), patch.object(liquid_glass,'sync_rounding',return_value='smooth') as mask:
            self.assertEqual(liquid_glass.apply_window_appearance(win,None,theme.Glass(True,renderer='clear'),prepared=True,shown=True),'opaque_rounded')
            mask.assert_called_once_with(win,enabled=True)
    def test_opaque_mask_failure_not_success(self):
        with patch.object(liquid_glass,'supported',return_value=True), patch.object(liquid_glass,'stop_native_blur',return_value=True), patch.object(liquid_glass,'sync_rounding',return_value='failed'):
            self.assertEqual(liquid_glass.apply_window_appearance(SimpleNamespace(),None,theme.Glass(True,renderer='clear'),prepared=True,shown=True),'failed')
    def test_all_edges(self):
        rect=(-100,50,1000,700)
        expected=[(-80,50,980,700),(-100,50,1020,700),(-100,80,1000,670),(-100,50,1000,730),(-80,80,980,670),(-100,80,1020,670),(-80,50,980,730),(-100,50,1020,730)]
        for edge,target in zip(resize.EDGES,expected):
            self.assertEqual(resize.resized_geometry(rect,(20,30),edge,(960,600),(3000,2000)),target)
    def test_clamp_preserves_opposite_edge(self):
        self.assertEqual(resize.resized_geometry((100,100,1000,700),(500,500),'top_left',(960,600),(3000,2000)),(140,200,960,600))
        self.assertEqual(resize.resized_geometry((100,100,1000,700),(-5000,-5000),'top_left',(960,600),(3000,2000)),(-1900,-1200,3000,2000))
    def test_handles_cover_all_eight_edges(self):
        handles=resize.handle_rects(1000,700)
        self.assertEqual(set(handles),set(resize.EDGES))
        self.assertEqual(handles['bottom_right'],(968,668,32,32))
        self.assertEqual(handles['right'],(994,32,6,636))
        self.assertEqual(handles['top'],(32,0,936,6))
    def test_native_resize_refusal_falls_back(self):
        win=Mock(); handle=win.windowHandle.return_value
        handle.startSystemResize.return_value=True
        self.assertTrue(resize.start_system_resize(win,1))
        handle.startSystemResize.return_value=False
        self.assertFalse(resize.start_system_resize(win,1))
        handle.startSystemResize.side_effect=RuntimeError('unsupported')
        self.assertFalse(resize.start_system_resize(win,1))
    def test_opaque_outer_surface_transparent_only_for_custom_frame(self):
        g=theme.Glass(True,renderer='clear')
        style=theme.palette_style(theme.colors_for(glass=g),g,False)
        self.assertIn('QMainWindow#OrbitWindow[orbitRounded="true"] { background: transparent; }',style)
