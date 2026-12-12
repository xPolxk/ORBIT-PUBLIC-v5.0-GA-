"""Pure palette contracts and simulated GUI persistence; no native Qt claims."""
import unittest
from itertools import product
from types import SimpleNamespace
from unittest.mock import Mock,patch
from tests import qt_stubs
from orbit.ui import theme, workspace, analytics
from tests.test_workspace import Config


class PaletteTests(unittest.TestCase):
    def test_roundtrip_and_safe_fallback(self):
        for value in ('dark:#360832','light:#ABCDEF','system:#123456'):
            self.assertEqual(theme.Appearance.parse(value).serialize(),value.lower())
        for value in (None, '', 'light', 'invalid:#123456', 'light:#xyzxyz', 'dark:#abcdef; color:red', 'dark:#abc', ['light']):
            with self.subTest(value=value):
                self.assertEqual(theme.Appearance.parse(value),theme.Appearance())

    def test_system_fallback_is_dark_and_explicit_modes_override(self):
        self.assertEqual(theme.resolved_mode(theme.Appearance('system'),'light'),'light')
        self.assertEqual(theme.resolved_mode(theme.Appearance('system'),'unknown'),'dark')
        self.assertEqual(theme.resolved_mode(theme.Appearance('dark'),'light'),'dark')
        self.assertEqual(theme.resolved_mode(theme.Appearance('light'),'dark'),'light')

    def test_contrast_of_palette_contract(self):
        # Sample extremes and the RGB cube; no pixel rendering is claimed.
        for mode,(r,g,b) in product(('dark','light'),product((0,64,128,192,255),repeat=3)):
            accent=f'#{r:02x}{g:02x}{b:02x}'
            colors=theme.colors_for(theme.Appearance(mode,accent))
            for fg,bg,limit in [('text','bg',4.5),('subtle','sidebar',4.5),('section','graph',4.5),
                                ('on_accent','accent',4.5),('on_hover','accent_hover',4.5),
                                ('selection_text','selection',4.5),('accent_text','bg',4.5),
                                ('accent_text','panel',4.5),('focus','hover',3),('bar','graph',3),
                                ('high','selection',4.5),('medium','selection',4.5),('low','selection',4.5)]:
                self.assertGreaterEqual(theme.contrast(colors[fg],colors[bg]),limit,(mode,accent,fg,bg))

    def test_stylesheet_contains_real_palette_and_no_unexpanded_tokens(self):
        for mode in ('dark','light'):
            cfg=theme.Appearance(mode,'#360832')
            style=theme.style_for(cfg); colors=theme.colors_for(cfg)
            self.assertNotIn('$',style)
            for key in ('bg','accent','on_accent','selection','focus'):
                self.assertIn(colors[key],style)
            self.assertIn('QToolTip',style)
            self.assertIn('QCalendarWidget',style)


class AppearancePersistenceTests(unittest.TestCase):
    def fixture(self):
        return SimpleNamespace(_appearance=theme.Appearance(), apply_appearance=Mock(),sync_appearance_controls=Mock())

    def test_commit_updates_appearance_only_after_persistence(self):
        obj=self.fixture(); cfg=Config(); cfg.values[workspace.AUTO_KEY]='accepted-v1'
        selected=theme.Appearance('light','#360832')
        with patch.object(workspace.preferences,'settings',return_value=cfg):
            self.assertTrue(workspace.WorkspaceMixin.change_appearance(obj,selected))
        self.assertEqual(obj._appearance,selected)
        self.assertEqual(cfg.values, {workspace.AUTO_KEY:'accepted-v1',theme.KEY:selected.serialize()})
        obj.apply_appearance.assert_called_once_with()

    def test_failed_write_preserves_displayed_appearance(self):
        obj=self.fixture(); original=obj._appearance
        with patch.object(workspace,'persist',side_effect=OSError('synthetic')),patch.object(workspace,'QMessageBox') as box:
            self.assertFalse(workspace.WorkspaceMixin.change_appearance(obj,theme.Appearance('light')))
        self.assertEqual(obj._appearance,original); obj.apply_appearance.assert_not_called(); obj.sync_appearance_controls.assert_called_once_with(); box.warning.assert_called_once()

    def test_corrupt_config_falls_back_without_writing(self):
        obj=self.fixture(); cfg=Config(); cfg.values[theme.KEY]='garbage'
        workspace.WorkspaceMixin.load_appearance(obj,cfg)
        self.assertEqual(obj._appearance,theme.Appearance()); self.assertEqual(cfg.values[theme.KEY],'garbage')
        obj.apply_appearance.assert_called_once_with()

    def test_color_choice_cancel_does_not_change_preference(self):
        obj=self.fixture(); obj.change_appearance=Mock()
        with patch.object(workspace.QInputDialog,'getText',return_value=('#360832',False),create=True):
            workspace.WorkspaceMixin.choose_accent(obj)
        obj.change_appearance.assert_not_called()


class GraphAppearanceTests(unittest.TestCase):
    def test_timeline_calculates_color_per_lane_not_per_interval(self):
        graph=SimpleNamespace(mode='timeline',bounds=(0,3600),spans=[('app'+str(i%2),i,i+1) for i in range(100)],width=lambda:800,height=lambda:220,rect=Mock())
        painter=Mock()
        with patch.object(analytics,'QPainter',return_value=painter),patch.object(theme,'legible',wraps=theme.legible) as color:
            analytics.ActivityGraph.paintEvent(graph,None)
        self.assertEqual(color.call_count,2)
        self.assertEqual(painter.fillRect.call_count,101)  # background + all intervals
        painter.end.assert_called_once_with()
