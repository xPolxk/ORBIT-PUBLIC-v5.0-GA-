"""RC2: functional UI contracts without claiming native rendering."""
import struct
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, MagicMock, patch
from tests import qt_stubs
from tests.test_workspace import Config
from orbit.ui import main, navigation as nav, workspace as ws, theme
from orbit.ui.branding import ASSETS

class StartupDefaults(unittest.TestCase):
    def test_unset_journal_on_but_other_sources_not_authorized(self):
        c=Config()
        self.assertTrue(ws.journal_on_open(c))
        self.assertFalse(ws.enabled(c,ws.VLC_KEY))
        self.assertIsNone(ws.steam_setting(c))
    def test_explicit_off_and_corrupt_marker_fail_closed(self):
        c=Config()
        for value in ('',False,None,'invalid','accepted-v2'):
            with self.subTest(value=value):
                c.values[ws.AUTO_KEY]=value
                self.assertFalse(ws.journal_on_open(c))
    def test_unreadable_ini_does_not_autostart(self):
        c=Config(); c.error=ws.QSettings.Status.AccessError
        self.assertFalse(ws.journal_on_open(c))
    def test_attach_worker_only_autostarts_authorized_persistent_storage(self):
        for enabled,temporary,expected in [(True,False,True),(False,False,False),(True,True,False)]:
            with self.subTest(enabled=enabled,temporary=temporary):
                obj=Mock(); obj._auto_journal=enabled; obj._temporary_storage=temporary; obj.current_view='history'; obj.analytics_pages={}
                with patch.multiple(main,SerialWorker=Mock(),ReadOnlyWorker=Mock(),HistoryReader=Mock(),LatestReader=Mock(),ReferenceGroup=Mock(),ManualReader=Mock(),QTimer=Mock()):
                    main.MainWindow.attach_worker(obj)
                self.assertEqual(obj.start_live_authorized.called,expected)

class NavigationContracts(unittest.TestCase):
    def test_optional_views_hidden_without_losing_explicit_choices(self):
        keys=[key for _,key in main.NAV_ITEMS]; c=Config()
        self.assertEqual(ws.hidden_tabs(c,keys),{'files','web','games','media'})
        c.values[ws.HIDDEN_KEY]=''
        self.assertEqual(ws.hidden_tabs(c,keys),set())
    def test_primary_secondary_and_archive_anchor(self):
        order=nav.grouped_order(['web','archive','Tout','games','stats','media','calendar','processes'])
        self.assertEqual(order,['Tout','stats','processes','archive','web','games','media','calendar'])
    def test_cannot_move_across_groups_or_archive(self):
        obj=SimpleNamespace(_nav_order=['Tout','stats','archive','web'],_hidden_tabs=set(),change_nav_order=Mock())
        for a,b in [('web','Tout'),('archive','stats'),('stats','archive')]:
            self.assertFalse(ws.WorkspaceMixin.move_nav(obj,a,b))
            self.assertFalse(ws.WorkspaceMixin.move_settings_nav(obj,a,b))
        obj.change_nav_order.assert_not_called()
    def test_settings_can_reorder_hidden_optional_view(self):
        obj=SimpleNamespace(_nav_order=['Tout','archive','web','games','media'],change_nav_order=Mock(return_value=True),_hidden_tabs={'games'})
        self.assertFalse(ws.WorkspaceMixin.move_nav(obj,'games','web'))
        self.assertTrue(ws.WorkspaceMixin.move_settings_nav(obj,'games','web'))
        obj.change_nav_order.assert_called_once_with(['Tout','archive','games','web','media'])
    def test_secondary_panel_controls_only_visibility(self):
        obj=SimpleNamespace(_secondary_button=Mock(),_secondary_panel=Mock(),_auto_journal=True)
        ws.WorkspaceMixin.toggle_secondary_navigation(obj,True)
        self.assertTrue(obj._secondary_open); obj._secondary_panel.setVisible.assert_called_with(True)
        ws.WorkspaceMixin.toggle_secondary_navigation(obj,False)
        self.assertFalse(obj._secondary_open); self.assertTrue(obj._auto_journal)

class AppearanceContracts(unittest.TestCase):
    def test_windows_accent_roundtrip_and_fallback(self):
        cfg=theme.Appearance('dark','#360832',True)
        self.assertEqual(theme.Appearance.parse(cfg.serialize()),cfg)
        self.assertEqual(theme.colors_for(cfg,system_accent='#ABCDEF')['accent'],'#abcdef')
        self.assertEqual(theme.colors_for(cfg,system_accent='bad')['accent'],'#360832')
        self.assertEqual(theme.colors_for(theme.Appearance('dark','#360832'),system_accent='#abcdef')['accent'],'#360832')
    def test_windows_accent_read_only_abgr(self):
        reg=MagicMock(); reg.REG_DWORD=4; reg.QueryValueEx.return_value=(0xff332211,4)
        with patch.dict('sys.modules',{'winreg':reg}):
            self.assertEqual(theme.windows_accent(),'#112233')
        self.assertEqual(reg.OpenKey.call_args.args[-1],reg.KEY_READ)
        reg.SetValueEx.assert_not_called()
    def test_windows_accent_unavailable(self):
        reg=Mock(); reg.OpenKey.side_effect=OSError('denied')
        with patch.dict('sys.modules',{'winreg':reg}): self.assertIsNone(theme.windows_accent())
    def test_logo_assets_are_valid_png_and_ico_headers(self):
        for mode in ('light','dark'):
            data=(ASSETS/f'wordmark_{mode}.png').read_bytes()
            self.assertEqual(data[:8],b'\x89PNG\r\n\x1a\n')
            width,height=struct.unpack('>II',data[16:24]); self.assertGreater(width,height*3)
        data=(ASSETS/'orbit.ico').read_bytes(); reserved,kind,count=struct.unpack('<HHH',data[:6]); self.assertEqual((reserved,kind),(0,1)); self.assertGreaterEqual(count,5)
    def test_scrollbars_and_flat_stat_cards_in_both_modes(self):
        for mode in ('dark','light'):
            style=theme.style_for(theme.Appearance(mode))
            self.assertIn('QScrollBar::handle:vertical',style)
            self.assertIn('QFrame#StatCard { background:',style)
            self.assertNotIn('qlineargradient',style)
