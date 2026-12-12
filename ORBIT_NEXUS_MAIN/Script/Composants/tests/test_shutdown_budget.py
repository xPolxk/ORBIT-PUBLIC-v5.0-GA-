"""Shutdown contract: shared read deadline and nonblocking writer finalization."""
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from tests import qt_stubs
from orbit.core.worker import SerialWorker, ReadOnlyWorker
from orbit.core.reference_sync import ReferenceGroup
from orbit.ui.main import MainWindow
from orbit.ui import main, polling
from scripts.odk_core.report import safe_evidence


class ShutdownBudgetTests(unittest.TestCase):
    def test_all_read_lanes_retired_with_one_budget(self):
        # Virtual clock: the first two lanes consume the entire budget.
        t=[0.0]; calls=[]
        def lane(name):
            def close(timeout):
                calls.append((name,timeout)); t[0]+=min(.15,timeout); return False
            return SimpleNamespace(close=close)
        w=SimpleNamespace(**{'_'+n+'_reader':lane(n) for n in ('analytics','history','chrome','manual','reference','process')})
        with patch.object(main.time,'monotonic',side_effect=lambda:t[0]):
            MainWindow.close_readers(w,timeout=.2)
        self.assertEqual([x[0] for x in calls],['analytics','history','chrome','manual','reference','process'])
        self.assertAlmostEqual(calls[0][1],.2); self.assertAlmostEqual(calls[1][1],.05)
        self.assertEqual([v for _,v in calls[2:]],[0,0,0,0])
        self.assertTrue(all(getattr(w,'_'+n+'_reader') is None for n,_ in calls))

    def test_reference_group_does_not_short_circuit(self):
        g=ReferenceGroup(); t=[0.]; calls=[]
        def blocked(timeout): calls.append(timeout); t[0]+=timeout; return False
        def other(timeout): calls.append(timeout); return True
        g.lanes={'VLC':SimpleNamespace(close=blocked),'Steam':SimpleNamespace(close=other)}
        with patch.object(main.time,'monotonic',side_effect=lambda:t[0]): self.assertFalse(g.close(.2))
        self.assertEqual(calls,[.2,0])

    def test_real_read_threads_retire_and_drop_late_results(self):
        release=threading.Event(); readers=[ReadOnlyWorker() for _ in range(6)]; entered=[threading.Event() for _ in readers]
        w=SimpleNamespace(**{'_'+n+'_reader':r for n,r in zip(('analytics','history','chrome','manual','reference','process'),readers)})
        try:
            for r,e in zip(readers,entered): self.assertTrue(r.submit('read',lambda e=e:(e.set(),release.wait(3),42)))
            self.assertTrue(all(e.wait(1) for e in entered))
            start=time.monotonic(); MainWindow.close_readers(w,.05); elapsed=time.monotonic()-start
            self.assertLess(elapsed,.5); self.assertTrue(all(r.closed for r in readers))
            self.assertTrue(all(r.poll() is None for r in readers))
        finally:
            release.set()
            for r in readers: self.assertTrue(r.close(1))

    def test_writer_finalizer_not_joined_on_gui(self):
        entered=threading.Event(); release=threading.Event()
        def finalize(): entered.set(); release.wait(3)
        worker=SerialWorker(finalize=finalize)
        w=SimpleNamespace(_worker=worker,_quit_after_worker=True,sync_live_status=Mock(),status=Mock(),worker_timer=Mock(),close=Mock())
        try:
            start=time.monotonic(); MainWindow.finish_worker_stop(w,None)
            self.assertLess(time.monotonic()-start,.5); self.assertTrue(entered.wait(1))
            self.assertIs(w._worker,worker); self.assertTrue(polling.pending(w)); w.close.assert_not_called()
            self.assertFalse(worker.submit('late',lambda:None))
            MainWindow._process_worker_cycle(w); w.close.assert_not_called()
            release.set(); deadline=time.monotonic()+2
            while w._worker is not None and time.monotonic()<deadline:
                MainWindow._process_worker_cycle(w); time.sleep(.005)
            self.assertIsNone(w._worker); self.assertTrue(w._writer_shutdown_confirmed); w.close.assert_called_once()
        finally: release.set(); worker.close(1)

    def test_repeated_close_while_finalizing_does_not_resubmit(self):
        w=SimpleNamespace(_writer_finalizing=True,_session_ending=False,save_preferences=Mock(),stop_live=Mock())
        event=Mock(); MainWindow.closeEvent(w,event)
        event.ignore.assert_called_once(); w.save_preferences.assert_not_called(); w.stop_live.assert_not_called()

    def test_confirmed_writer_shutdown_does_not_flush_on_gui_again(self):
        w=SimpleNamespace(_quitting=True,_writer_shutdown_confirmed=True,_worker=None,save_preferences=Mock(),stop_live=Mock(),safety_timer=Mock(),view_timer=Mock(),watcher=Mock(),search_timer=Mock(),tray=None)
        event=Mock()
        with patch.object(main.QApplication,'quit',create=True): MainWindow.closeEvent(w,event)
        w.stop_live.assert_not_called(); event.accept.assert_called_once()

    def test_skip_evidence_only_known_test_identifiers(self):
        raw="test_x (tests.test_details.Fake.test_x) ... skipped 'private C:/Users/Example'\n" \
            "test_y (tests.test_private.Fake.test_y) ... skipped 'private'\n"
        data=safe_evidence('tests',raw)
        self.assertEqual(data['skipped_tests'],[{'test':'test_x','class':'tests.test_details.Fake.test_x'}]); self.assertNotIn('private',str(data))

class SettingsBackgroundTests(unittest.TestCase):
    def test_vlc_persist_deferred_and_state_updated_after_success(self):
        from orbit.ui import workspace as m
        w=SimpleNamespace(worker_idle=lambda:True,_vlc_auto=True,submit_maintenance=Mock(return_value=True),apply_vlc_auto=Mock())
        with patch.object(m,'persist') as persist,patch.object(m.preferences,'settings',return_value='cfg'):
            m.WorkspaceMixin.configure_vlc_auto(w)
            persist.assert_not_called(); w.apply_vlc_auto.assert_not_called()
            _,run,done,fail=w.submit_maintenance.call_args.args
            run(); persist.assert_called_once_with('cfg',m.VLC_KEY,''); done(None); w.apply_vlc_auto.assert_called_once_with(False)

    def test_steam_path_validation_deferred_and_rejected_before_persist(self):
        from orbit.ui import workspace as m
        from pathlib import Path
        w=SimpleNamespace(worker_idle=lambda:True,_steam_path=None,submit_maintenance=Mock(return_value=True),apply_steam_auto=Mock())
        with patch.object(m,'QMessageBox',SimpleNamespace(Yes=1,No=2,question=Mock(return_value=1))),patch.object(m.QFileDialog,'getExistingDirectory',create=True,return_value='synthetic'),patch.object(m.details,'checked_local',return_value=Path('wrong')) as checked,patch.object(m,'persist') as persist:
            m.WorkspaceMixin.configure_steam_auto(w); checked.assert_not_called()
            _,run,done,fail=w.submit_maintenance.call_args.args
            with self.assertRaises(ValueError): run()
            persist.assert_not_called(); w.apply_steam_auto.assert_not_called()

    def test_steam_revocation_persists_before_applying(self):
        from orbit.ui import workspace as m
        w=SimpleNamespace(worker_idle=lambda:True,_steam_path='synthetic',submit_maintenance=Mock(return_value=True),apply_steam_auto=Mock())
        with patch.object(m,'persist') as persist,patch.object(m.preferences,'settings',return_value='cfg'):
            m.WorkspaceMixin.configure_steam_auto(w); persist.assert_not_called()
            _,run,done,fail=w.submit_maintenance.call_args.args
            self.assertIsNone(run()); persist.assert_called_once_with('cfg',m.STEAM_KEY,''); done(None); w.apply_steam_auto.assert_called_once_with(None)
