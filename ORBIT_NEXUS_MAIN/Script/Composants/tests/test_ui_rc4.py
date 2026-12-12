import sqlite3
import unittest
from datetime import date, timedelta
from pathlib import Path
from itertools import product
from types import SimpleNamespace
from unittest.mock import Mock, patch
from tests import qt_stubs
from orbit.core import analytics
from orbit.core.history import QueryCancelled
from orbit.ui import theme, workspace, navigation
from tests.test_workspace import Config

class ScreenTimeTests(unittest.TestCase):
    def setUp(self):
        self.con=sqlite3.connect(':memory:'); self.addCleanup(self.con.close)
        analytics.ensure_schema(self.con); self.day=date(2026,12,7); self.start,self.end=analytics.day_bounds(self.day)
    def add(self, app, a,b, session='s'):
        self.con.execute('INSERT INTO usage_spans(session,app,start,end) VALUES(?,?,?,?)',(session,app,self.start+a,self.start+b))
    def calc(self,period='Jour'):
        return analytics.screen_time(self.con,self.day,period)
    def test_empty_is_unknown_not_inactive(self):
        result=self.calc(); self.assertEqual(result['seconds'],0); self.assertIsNone(result['mean']); self.assertEqual(result['observed_days'],0)
    def test_duplicates_unioned_and_adjacent_merge(self):
        self.add('a',0,10); self.add('a',3,8,'other'); self.add('a',10,20)
        result=self.calc(); self.assertEqual(result['seconds'],20); self.assertEqual(result['apps'],[('a',20,1)])
    def test_conflicting_app_not_double_counted(self):
        self.add('a',0,10); self.add('b',5,15)
        result=self.calc(); self.assertEqual(result['seconds'],15); self.assertEqual(result['ambiguous_seconds'],5); self.assertEqual(sum(r[1] for r in result['apps']),10)
    def test_gap_not_inferred(self):
        self.add('a',0,10); self.add('a',30,40); self.assertEqual(self.calc()['apps'],[('a',20,2)])
    def test_midnight_and_end_clipped(self):
        self.add('a',-3,5); self.add('b',self.end-self.start-3,self.end-self.start+5)
        self.assertEqual(self.calc()['seconds'],8)
    def test_observed_days_denominator(self):
        prev=analytics.day_bounds(self.day-timedelta(days=2))[0]-self.start
        self.add('a',prev,prev+30); self.add('a',0,10)
        result=self.calc('7 jours'); self.assertEqual(result['observed_days'],2); self.assertEqual(result['mean'],20); self.assertEqual(result['calendar_days'],7)
        self.assertEqual(sum(v for _,v in result['bins']),40)
    def test_hour_bins_split(self):
        self.add('a',3598,3603); result=self.calc(); self.assertEqual([v for _,v in result['bins'][:2]],[2,3])
    def test_cancellation(self):
        self.add('a',0,1)
        with self.assertRaises(QueryCancelled): analytics.screen_time(self.con,self.day,'Jour',lambda:True)
    def test_events_not_used_for_duration(self):
        self.con.execute('CREATE TABLE events (event_time REAL)'); self.con.execute('INSERT INTO events VALUES(?)',(self.start+10,)); self.assertEqual(self.calc()['seconds'],0)
    def test_year_bins_and_conservation(self):
        self.add('a',0,1); result=self.calc('365 jours'); self.assertEqual(len(result['bins']),365); self.assertEqual(sum(v for _,v in result['bins']),1)

class GlassTests(unittest.TestCase):
    def test_roundtrip(self):
        for value in (theme.Glass(),theme.Glass(True,'#360832',100)):
            self.assertEqual(theme.Glass.parse(value.serialize()),value)
    def test_malformed_safe(self):
        for value in ('2:#ffffff:45','1:#xyzxyz:30','1:#000000:101',None,'1:#abcdef:-2'):
            self.assertEqual(theme.Glass.parse(value),theme.Glass())
    def test_glass_contrast_and_opaque_history(self):
        for mode,tint in product(('dark','light'),('#ffffff','#000000','#ff0000','#8660b5','#00ff00','#484b50')):
            cfg=theme.Appearance(mode); base=theme.colors_for(cfg); c=theme.colors_for(cfg,glass=theme.Glass(True,tint,100))
            for k in ('bg','base','alt','panel','graph'): self.assertEqual(c[k],base[k])
            for k in ('sidebar','nav_card','setting_panel','button'): self.assertGreaterEqual(theme.contrast(c['text'],c[k]),4.5)
    def test_disabled_matches_baseline(self):
        self.assertEqual(theme.style_for(),theme.style_for(glass=theme.Glass(False,'#ff0000',100)))
    def test_glass_persists_only_after_success(self):
        o=SimpleNamespace(_glass=theme.Glass(),apply_appearance=Mock(),sync_glass_controls=Mock()); cfg=Config(); value=theme.Glass(True,'#360832',65)
        with patch.object(workspace.preferences,'settings',return_value=cfg): self.assertTrue(workspace.WorkspaceMixin.change_glass(o,value))
        self.assertEqual(o._glass,value); self.assertEqual(cfg.values[theme.GLASS_KEY],value.serialize())
        with patch.object(workspace,'persist',side_effect=OSError()),patch.object(workspace,'QMessageBox'):
            self.assertFalse(workspace.WorkspaceMixin.change_glass(o,theme.Glass()))
        self.assertEqual(o._glass,value)

class NavigationTests(unittest.TestCase):
    def test_icon_assets_cover_all_routes_both_themes(self):
        from orbit.ui.main import NAV_ITEMS
        self.assertEqual(set(navigation.NAV_ICON_KEYS),{k for _,k in NAV_ITEMS}|{'settings','other'})
        for key in navigation.NAV_ICON_KEYS:
            for mode in ('light','dark'):
                self.assertEqual((navigation.ASSETS/'navigation'/f'{key}_{mode}.png').read_bytes()[:8],b'\x89PNG\r\n\x1a\n')
    def test_toggle_persists_and_calls_animation(self):
        o=SimpleNamespace(_sidebar_animating=False,_sidebar_collapsed=False,set_sidebar_mode=Mock()); cfg=Config()
        with patch.object(workspace.preferences,'settings',return_value=cfg): workspace.WorkspaceMixin.toggle_sidebar(o)
        self.assertEqual(cfg.values[workspace.SIDEBAR_KEY],'collapsed'); o.set_sidebar_mode.assert_called_once_with(True)
    def test_toggle_ignores_reentry(self):
        o=SimpleNamespace(_sidebar_animating=True,set_sidebar_mode=Mock()); workspace.WorkspaceMixin.toggle_sidebar(o); o.set_sidebar_mode.assert_not_called()
    def test_instant_restore_sets_width(self):
        o=SimpleNamespace(render_sidebar_mode=Mock(),_sidebar_scroll=Mock())
        workspace.WorkspaceMixin.set_sidebar_mode(o,True,False); o._sidebar_scroll.setFixedWidth.assert_called_with(64)
        workspace.WorkspaceMixin.set_sidebar_mode(o,False,False); o._sidebar_scroll.setFixedWidth.assert_called_with(232)

    def test_sidebar_animation_has_single_width_writer_and_exact_final_bounds(self):
        for collapsed, start, target in ((True,232,64),(False,64,232)):
            with self.subTest(collapsed=collapsed):
                scroll=Mock(); scroll.width.return_value=start
                window=SimpleNamespace(render_sidebar_mode=Mock(),_sidebar_scroll=scroll,
                    _sidebar_frame=Mock(),_sidebar_toggle=Mock())
                with patch.object(workspace,'QVariantAnimation') as animation, patch.object(workspace,'QGraphicsOpacityEffect'):
                    workspace.WorkspaceMixin.set_sidebar_mode(window,collapsed)
                    animation.assert_called_once_with(window)
                    anim=animation.return_value
                    progress=anim.valueChanged.connect.call_args.args[0]
                    finish=anim.finished.connect.call_args.args[0]
                    progress((start+target)//2)
                    finish()
                    scroll.setFixedWidth.assert_called_with(target)
                    scroll.setMinimumWidth.assert_not_called()
                    scroll.setMaximumWidth.assert_not_called()
                    self.assertFalse(window._sidebar_animating)
                    self.assertIsNone(window._sidebar_animation)
                    window._sidebar_toggle.setEnabled.assert_called_with(True)
                    window.render_sidebar_mode.assert_called_with(collapsed)
