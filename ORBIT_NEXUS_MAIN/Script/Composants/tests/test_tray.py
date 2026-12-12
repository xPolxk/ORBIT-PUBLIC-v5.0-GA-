"""Tests de logique de la zone de notification (Qt simulé, aucun bureau requis)."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from tests.controller_fixture import live_window
from tests import qt_stubs  # noqa: F401
from orbit.ui import main


class TrayTests(unittest.TestCase):
    def window(self, available=True):
        w = SimpleNamespace(_quitting=False, _tray_notice_shown=False,
            close_to_tray=True, tray=Mock() if available else None,
            collector=SimpleNamespace(enabled=True), hide=Mock(), close=Mock(), stop_live=Mock(),
            safety_timer=Mock(), view_timer=Mock(), watcher=Mock(), search_timer=Mock(), tray_hint=Mock(), save_preferences=Mock())
        if w.tray is not None:
            w.tray.isVisible.return_value = True
        return w

    def test_close_hides_without_stopping_collectors(self):
        w, event = self.window(), Mock()
        with patch.object(main.QSystemTrayIcon, 'isSystemTrayAvailable', create=True, return_value=True):
            main.MainWindow.closeEvent(w, event)
            main.MainWindow.closeEvent(w, event)
        self.assertEqual(event.ignore.call_count, 2)
        w.hide.assert_called()
        w.stop_live.assert_not_called()
        w.safety_timer.stop.assert_not_called()
        w.tray.showMessage.assert_called_once()
        self.assertFalse(w._quitting)

    def test_quit_menu_stops_timers_and_hides_icon(self):
        w, event = self.window(), Mock()
        main.MainWindow.quit_application(w)
        self.assertTrue(w._quitting)
        w.close.assert_called_once()
        with patch.object(main.QApplication, 'quit', create=True):
            main.MainWindow.closeEvent(w, event)
        w.stop_live.assert_called_once()
        w.safety_timer.stop.assert_called_once()
        w.watcher.blockSignals.assert_called_once_with(True)
        w.tray.hide.assert_called_once()
        event.accept.assert_called_once()

    def test_no_tray_means_normal_exit(self):
        w, event = self.window(False), Mock()
        with patch.object(main.QApplication, 'quit', create=True):
            main.MainWindow.closeEvent(w, event)
        w.hide.assert_not_called()
        w.stop_live.assert_called_once()
        event.accept.assert_called_once()

    def test_close_option_disabled_means_normal_exit(self):
        w, event = self.window(), Mock()
        main.MainWindow.set_close_to_tray(w, False)
        with patch.object(main.QApplication, 'quit', create=True):
            main.MainWindow.closeEvent(w, event)
        w.hide.assert_not_called()
        event.accept.assert_called_once()

    def test_tray_unavailable_after_setup_means_normal_exit(self):
        w, event = self.window(), Mock()
        with patch.object(main.QSystemTrayIcon, 'isSystemTrayAvailable', create=True, return_value=False), patch.object(main.QApplication, 'quit', create=True):
            main.MainWindow.closeEvent(w, event)
        event.accept.assert_called_once()
        w.hide.assert_not_called()

    def test_hidden_window_collects_without_rendering(self):
        w = live_window()
        w.collector.session.poll.return_value = 1
        with patch.object(main.live, 'foreground', return_value=None):
            main.MainWindow.poll_live(w)
        w.collector.session.poll.assert_called_once()
        w.refresh_table.assert_not_called()

    def test_start_from_tray_restores_window_for_consent(self):
        w = SimpleNamespace(collector=SimpleNamespace(enabled=False), restore_from_tray=Mock(), toggle_live=Mock())
        main.MainWindow.tray_toggle_live(w)
        w.restore_from_tray.assert_called_once()
        w.toggle_live.assert_called_once()

    def test_stop_from_tray_does_not_restore_window(self):
        w = SimpleNamespace(collector=SimpleNamespace(enabled=True), restore_from_tray=Mock(), toggle_live=Mock())
        main.MainWindow.tray_toggle_live(w)
        w.restore_from_tray.assert_not_called()
        w.toggle_live.assert_called_once()
