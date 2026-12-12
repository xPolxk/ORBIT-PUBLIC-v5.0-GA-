import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from tests import qt_stubs
from orbit.ui import liquid_glass as corners, theme


class SmoothCornersTests(unittest.TestCase):
    def test_radius_and_dpi(self):
        self.assertEqual(corners.mask_geometry(1000,600,1), (1000,600,28))
        self.assertEqual(corners.mask_geometry(1001,601,1.25), (1252,752,28))
        self.assertEqual(corners.mask_geometry(40,100,2), (80,200,20))
        for dpr in (0,-1,float('nan'),float('inf')):
            with self.assertRaises(ValueError):
                corners.mask_geometry(100,100,dpr)

    def test_smooth_path_does_not_request_native_blur(self):
        window=SimpleNamespace()
        with patch.object(corners,'supported',return_value=True), patch.object(corners,'sync_rounding',return_value='smooth') as sync, patch.object(corners,'request') as request:
            self.assertEqual(corners.apply_window_appearance(window,None,theme.Glass(True),prepared=True,shown=True),'smooth')
            sync.assert_called_once_with(window,enabled=True)
            request.assert_not_called()

    def test_square_when_maximized_or_fullscreen(self):
        for maxed,full in ((True,False),(False,True),(True,True)):
            window=SimpleNamespace(isMaximized=lambda:maxed,isFullScreen=lambda:full,_smooth_corner_effect=Mock())
            self.assertEqual(corners.sync_rounding(window,enabled=True),'cleared')
            window._smooth_corner_effect.setEnabled.assert_called_once_with(False)

    def test_disabled_clears_effect(self):
        window=SimpleNamespace(_smooth_corner_effect=Mock())
        self.assertEqual(corners.sync_rounding(window,enabled=False),'cleared')
        window._smooth_corner_effect.setEnabled.assert_called_once_with(False)

    def test_no_premature_window_access(self):
        window=Mock()
        with patch.object(corners,'supported',return_value=True),patch.object(corners,'sync_rounding') as sync:
            self.assertEqual(corners.apply_window_appearance(window,None,theme.Glass(True),prepared=True,shown=False),'pending')
            sync.assert_not_called()
            window.winId.assert_not_called()

    def test_failed_mask_not_reported_as_success(self):
        with patch.object(corners,'supported',return_value=True),patch.object(corners,'sync_rounding',return_value='failed'):
            self.assertEqual(corners.apply_window_appearance(SimpleNamespace(),None,theme.Glass(True),prepared=True,shown=True),'failed')
