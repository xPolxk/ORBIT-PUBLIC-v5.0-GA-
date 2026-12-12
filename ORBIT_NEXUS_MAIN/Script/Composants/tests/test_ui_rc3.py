"""Sidebar styling contracts, independent of the native Qt renderer."""
import unittest
from itertools import product
from tests import qt_stubs
from orbit.ui import theme, navigation

class SidebarTests(unittest.TestCase):
    def test_sidebar_color_difference_deferred_cards_remain_distinct(self):
        for mode in ('dark', 'light'):
            with self.subTest(mode=mode):
                c = theme.colors_for(theme.Appearance(mode))
                self.assertEqual(c['bg'], c['sidebar'])
                self.assertGreater(theme.contrast(c['nav_card'], c['sidebar']), 1.07)

    def test_sidebar_selectors_are_isolated_from_settings(self):
        for mode in ('dark', 'light'):
            cfg = theme.Appearance(mode)
            c = theme.colors_for(cfg)
            s = theme.style_for(cfg)
            self.assertIn('QFrame#Sidebar, QScrollArea#SidebarScroll, QWidget#SidebarSecondary { background: '+c['sidebar'], s)
            self.assertIn('QStackedWidget#MainPages { background: '+c['bg'], s)
            self.assertIn('QPushButton#SidebarNav { text-align: left; padding: 8px 10px; background: '+c['nav_card'], s)
            self.assertIn('QPushButton#SidebarNav:checked', s)
            self.assertIn('QWidget#SettingRow { background: '+c['panel'], s)
            self.assertNotIn('qlineargradient', s)

    def test_sidebar_text_contrast_with_all_sampled_accents(self):
        for mode, rgb in product(('dark', 'light'), product((0,64,128,192,255), repeat=3)):
            c = theme.colors_for(theme.Appearance(mode, '#%02x%02x%02x' % rgb))
            for fg, bg, minimum in [('text','nav_card',4.5), ('text','nav_hover',4.5), ('nav_selection_text','nav_selection',4.5), ('nav_focus','nav_selection',3)]:
                self.assertGreaterEqual(theme.contrast(c[fg], c[bg]), minimum, (mode,rgb,fg,bg))

    def test_drag_grip_is_only_for_reorderable_tabs(self):
        self.assertEqual(navigation.sidebar_label('Historique','Tout'), '⠿  Historique')
        self.assertEqual(navigation.sidebar_label('Internet','web'), '⠿  Internet')
        self.assertEqual(navigation.sidebar_label('Archives','archive'), '    Archives')
