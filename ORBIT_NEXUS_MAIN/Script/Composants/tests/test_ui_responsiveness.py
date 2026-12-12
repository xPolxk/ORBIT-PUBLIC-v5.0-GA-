"""No native frame-rate claims: state, timing and paint scheduling contracts."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock,patch
from tests import qt_stubs
from orbit.ui import responsiveness as r, theme, polling

class Tree:
    def __init__(self,enabled=True,blocked=False):
        self.enabled=enabled; self.blocked=blocked; self.events=[]
    def updatesEnabled(self): return self.enabled
    def setUpdatesEnabled(self,value): self.enabled=value; self.events.append(('update',value))
    def blockSignals(self,value):
        old=self.blocked; self.blocked=value; self.events.append(('signal',value)); return old

class UIResponsiveness(unittest.TestCase):
    def test_batch_restores_and_suppresses_nested_signals(self):
        tree=Tree()
        with r.batch_tree(tree):
            self.assertFalse(tree.enabled); self.assertTrue(tree.blocked)
            with r.batch_tree(tree): self.assertTrue(tree.blocked)
            self.assertFalse(tree.enabled); self.assertTrue(tree.blocked)
        self.assertTrue(tree.enabled); self.assertFalse(tree.blocked)

    def test_batch_restores_existing_state_on_failure(self):
        tree=Tree(False,True)
        with self.assertRaises(RuntimeError):
            with r.batch_tree(tree): raise RuntimeError('synthetic')
        self.assertFalse(tree.enabled); self.assertTrue(tree.blocked)

    def test_scroll_quiet_guard_expires_and_honors_drag(self):
        tree=Mock(); slider=tree.verticalScrollBar.return_value; slider.isSliderDown.return_value=False
        w=SimpleNamespace(tree=tree,_history_interaction_at=10.)
        self.assertTrue(r.history_interacting(w,10.1)); self.assertFalse(r.history_interacting(w,10.5))
        slider.isSliderDown.return_value=True; self.assertTrue(r.history_interacting(w,20.))

    def test_probe_counts_late_callbacks_not_invented_click_timings(self):
        p=r.EventLoopProbe(0.)
        self.assertFalse(p.tick(.1)); self.assertFalse(p.tick(.35)); self.assertTrue(p.tick(8.))
        self.assertAlmostEqual(p.samples[1],150.); self.assertIn('2 retard(s)',p.summary()); self.assertIn('pas du délai clic',p.summary())

    def test_palette_cache_depends_on_snapshot_and_native_mode(self):
        glass=theme.Glass(True,renderer='blur'); c=theme.colors_for(glass=glass)
        a=theme.palette_style(c,glass,True); b=theme.palette_style(c,glass,True)
        self.assertIs(a,b); self.assertNotEqual(a,theme.palette_style(c,glass,False))
        c['bg']='#123456'; self.assertIn('#123456',theme.palette_style(c,glass,True)); self.assertNotIn('#123456',a)
        self.assertEqual(theme._palette_style.cache_info().maxsize,16)

    def test_duplicate_theme_does_not_repolish_application(self):
        app=Mock(); app._orbit_theme_palette_key=None; app.styleSheet.return_value=''
        app.setStyleSheet.side_effect=lambda style:setattr(app.styleSheet,'return_value',style)
        try:
            theme.apply(app,theme.Appearance()); theme.apply(app,theme.Appearance())
            self.assertEqual(app.setStyleSheet.call_count,1)
            theme.apply(app,theme.Appearance('light')); self.assertEqual(app.setStyleSheet.call_count,2)
        finally: theme._current=theme.colors_for()

    def test_poll_burst_backs_off_and_restarts_on_new_request(self):
        from tests.test_resource_budget import Timer
        w=SimpleNamespace(worker_timer=Timer(polling.IDLE_MS))
        with patch.object(polling.time,'monotonic',return_value=10.): polling.set_active(w,True)
        self.assertEqual(w.worker_timer.ms,polling.ACTIVE_MS)
        with patch.object(polling.time,'monotonic',return_value=10.6): polling.settle(w,True)
        self.assertEqual(w.worker_timer.ms,polling.LONG_JOB_MS)
        with patch.object(polling.time,'monotonic',return_value=11.): polling.set_active(w,True)
        self.assertEqual(w.worker_timer.ms,polling.ACTIVE_MS)
        polling.settle(w,False); self.assertEqual(w.worker_timer.ms,polling.IDLE_MS)

    def test_timing_only_while_probe_is_active_and_never_stores_arguments(self):
        @r.timed('historique')
        def action(window,value): return value
        w=SimpleNamespace(_latency_probe=None)
        with patch.object(r.time,'monotonic') as clock:
            self.assertEqual(action(w,'private'), 'private'); clock.assert_not_called()
        w._latency_probe=r.EventLoopProbe(0.)
        with patch.object(r.time,'monotonic',side_effect=[1.,1.02]): action(w,'private')
        w._latency_probe.tick(.1)
        self.assertIn('historique : 1 appel(s)',w._latency_probe.summary()); self.assertNotIn('private',w._latency_probe.summary())

    def test_hidden_history_result_not_rendered_and_scroll_guard_only_auto(self):
        from orbit.ui import main
        from orbit.core import storage,history
        from orbit.core.history_reader import Request,Outcome
        from datetime import date
        from pathlib import Path
        req=Request(Path('fake.db'),history.Filters(),0,1,date(2026,1,1))
        w=SimpleNamespace(_quitting=False,_history_reader=Mock(),current_view='settings',active_filters=Mock(return_value=req.filters),current_page=0,present_history=Mock(),_history_pending_auto=False,view_paused=False,tree=Mock())
        w._history_reader.poll.return_value=Outcome(req,value='synthetic')
        with patch.object(storage,'DB_PATH',req.db),patch.object(main.QApplication,'activeModalWidget',return_value=None),patch.object(main.QApplication,'activePopupWidget',return_value=None):
            main.MainWindow.process_history_reader(w); w.present_history.assert_not_called()
            w.current_view='history'; w._history_pending_auto=True
            with patch.object(r,'history_interacting',return_value=True):
                main.MainWindow.process_history_reader(w); w.present_history.assert_not_called()
                w._history_pending_auto=False; main.MainWindow.process_history_reader(w)
        w.present_history.assert_called_once_with('synthetic',req.filters,req.now,req.today)
