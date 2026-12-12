"""Read-lane recovery: real threads, controlled clock, no private data."""
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from orbit.core.worker import ReadOnlyWorker, RetirableReadWorker, SerialWorker
from orbit.core.history_reader import LatestReader
from orbit.core.manual_reader import ManualReader, Task
from orbit.core.reference_sync import ReferenceReader
from orbit.core.com_lane import ReadLane


def wait_result(worker):
    until = time.monotonic() + 2
    while time.monotonic() < until:
        result = worker.poll()
        if result is not None:
            return result
        time.sleep(.005)
    raise AssertionError('No result')


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.clock = [0]
        self.w = ReadOnlyWorker(timeout=10, clock=lambda:self.clock[0])
        self.addCleanup(self.w.close)

    def block(self, value='stale'):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def fn():
            entered.set()
            if not release.wait(5):
                raise RuntimeError('Test gate expired')
            return value
        return entered, release, fn

    def start_blocked(self, value='stale'):
        entered, release, fn = self.block(value)
        self.assertTrue(self.w.submit('read', fn))
        self.assertTrue(entered.wait(1))
        return release, self.w._thread

    def test_timeout_and_fresh_result_never_delivers_old(self):
        release, thread = self.start_blocked()
        self.clock[0] = 9; self.assertIsNone(self.w.poll())
        self.clock[0] = 10
        self.assertIsInstance(self.w.poll().error, TimeoutError)
        self.assertTrue(self.w.quarantined); self.assertFalse(self.w.busy)
        self.assertTrue(self.w.submit('fresh', lambda:42))
        self.assertEqual(wait_result(self.w).value,42)
        release.set(); thread.join(1); self.assertFalse(thread.is_alive())
        self.assertIsNone(self.w.poll()); self.assertFalse(self.w.quarantined)

    def test_two_stalls_never_spawn_third_then_recover(self):
        a, t1 = self.start_blocked('a'); self.clock[0]=10
        self.assertIsInstance(self.w.poll().error, TimeoutError)
        b, t2 = self.start_blocked('b'); self.clock[0]=30
        self.assertIsNone(self.w.poll()); self.assertTrue(self.w.busy)
        self.assertFalse(self.w.submit('third', lambda:3)); self.assertIs(self.w._thread,t2)
        a.set(); t1.join(1)
        self.assertIsInstance(self.w.poll().error, TimeoutError)
        self.assertTrue(self.w.submit('third',lambda:3)); self.assertEqual(wait_result(self.w).value,3)
        b.set(); t2.join(1); self.assertFalse(t2.is_alive()); self.assertIsNone(self.w.poll())

    def test_ready_result_wins_over_timeout(self):
        self.w.submit('read',lambda:7)
        end=time.monotonic()+1
        while self.w._current._results.empty() and time.monotonic()<end: time.sleep(.005)
        self.clock[0]=100
        self.assertEqual(self.w.poll().value,7); self.assertFalse(self.w.quarantined)

    def test_close_bounded_and_no_late_publication(self):
        a,t1=self.start_blocked(); self.clock[0]=10; self.w.poll()
        b,t2=self.start_blocked(); current=self.w._current
        start=time.monotonic(); self.assertFalse(self.w.close(.025))
        self.assertLess(time.monotonic()-start,.5)
        self.assertFalse(self.w.submit('closed',lambda:0)); self.assertIsNone(self.w.poll())
        a.set(); b.set(); t1.join(1); t2.join(1)
        self.assertFalse(t1.is_alive()); self.assertFalse(t2.is_alive())
        self.assertTrue(current._results.empty()); self.assertTrue(self.w.close())

    def test_retire_discards_already_published_result(self):
        w=RetirableReadWorker(); w.submit('read',lambda:object())
        end=time.monotonic()+1
        while w._results.empty() and time.monotonic()<end: time.sleep(.005)
        w.retire(); w._thread.join(1)
        self.assertFalse(w._thread.is_alive()); self.assertIsNone(w.poll())

    def test_writer_still_refuses_close_when_busy(self):
        w=SerialWorker(); entered,release,fn=self.block()
        try:
            w.submit('write',fn); self.assertTrue(entered.wait(1)); self.assertFalse(w.close(.01))
            release.set(); self.assertEqual(wait_result(w).value,'stale')
        finally:
            release.set(); w.close()

    def test_latest_pending_starts_after_timeout_and_cancel_set(self):
        entered,release,fn=self.block(); cancel_checks=[]
        def query(req,cancel):
            if req=='old':
                fn(); cancel_checks.append(cancel()); return 'old'
            return req
        r=LatestReader(query); r._worker=self.w
        r.request('old'); self.assertTrue(entered.wait(1)); r.request('middle'); r.request('latest')
        t=self.w._thread; self.clock[0]=10; self.assertIsNone(r.poll())
        self.assertEqual(wait_result(r).value,'latest')
        release.set(); t.join(1); self.assertEqual(cancel_checks,[True]); self.assertIsNone(r.poll())

    def test_latest_timeout_sets_cooperative_cancel_and_reports_error(self):
        entered,release,fn=self.block(); seen=[]
        def query(req,cancel): fn(); seen.append(cancel()); return req
        r=LatestReader(query); r._worker=self.w; r.request('old'); self.assertTrue(entered.wait(1)); t=self.w._thread
        self.clock[0]=10; self.assertIsInstance(r.poll().error,TimeoutError)
        release.set(); t.join(1); self.assertEqual(seen,[True])

    def test_latest_thread_launch_failure_is_delivered_not_raised(self):
        r=LatestReader(lambda req,cancel:req); r._worker=self.w
        with patch('orbit.core.worker.Thread.start',side_effect=RuntimeError('synthetic')):
            self.assertTrue(r.request('first'))
        self.assertIsInstance(r.poll().error,RuntimeError); self.assertFalse(r.busy)
        self.assertTrue(r.request('second')); self.assertEqual(wait_result(r).value,'second')

    def test_manual_timeout_never_admits_old_batch(self):
        r=ManualReader(); r.worker=self.w; entered,release,fn=self.block()
        task=Task('db','rules',fn,Mock(),Mock(),Mock()); admit=Mock(return_value=True)
        r.submit(task); self.assertTrue(entered.wait(1)); t=self.w._thread; self.clock[0]=10
        r.poll(lambda _:True,admit); self.assertFalse(r.busy); admit.assert_not_called()
        self.assertIsInstance(task.failed.call_args.args[0],TimeoutError)
        release.set(); t.join(1); r.poll(lambda _:True,admit); admit.assert_not_called()

    def test_reference_invalidated_timeout_does_not_admit_or_fail(self):
        r=ReferenceReader(); r.worker=self.w; entered,release,fn=self.block()
        r.submit('VLC','path','db','rules',lambda *_:fn()); self.assertTrue(entered.wait(1)); t=self.w._thread
        r.invalidate(); self.clock[0]=10; r.poll(); self.assertIsNone(r.request); self.assertIsNone(r.ready)
        admit,failed=Mock(),Mock(); r.take(lambda _:True,admit,failed)
        release.set(); t.join(1); r.poll(); admit.assert_not_called(); failed.assert_not_called()

    def test_chrome_cleanup_disallowed_while_quarantined(self):
        from tests import qt_stubs
        from orbit.ui import main
        release,t=self.start_blocked(); self.clock[0]=10; self.w.poll()
        w=SimpleNamespace(_chrome_reader=self.w,_chrome_request=None)
        with patch.object(main.QMessageBox,'information') as msg:
            self.assertFalse(main.MainWindow.chrome_cleanup_allowed(w)); msg.assert_called_once()
            release.set(); t.join(1); self.assertTrue(main.MainWindow.chrome_cleanup_allowed(w))

    def test_com_two_stalls_and_recovery(self):
        lane=ReadLane(recovery_after=10,clock=lambda:self.clock[0]); a,ra,fa=self.block('a'); b,rb,fb=self.block('b')
        self.assertEqual(lane.read(fa,.02).state,'timeout'); self.assertTrue(a.is_set())
        self.clock[0]=10; self.assertEqual(lane.read(fb,.02).state,'timeout'); self.assertTrue(b.is_set())
        self.clock[0]=30; third=Mock(return_value='fresh')
        self.assertEqual(lane.read(third,.02).state,'busy'); third.assert_not_called()
        ra.set(); end=time.monotonic()+1
        while lane._retired is not None and time.monotonic()<end: time.sleep(.005)
        self.assertEqual(lane.read(third,.5).value,'fresh'); rb.set()
        third.assert_called_once()

    def test_com_failed_replacement_does_not_release_old_native_call(self):
        lane=ReadLane(recovery_after=10,clock=lambda:self.clock[0]); entered,release,fn=self.block()
        self.assertEqual(lane.read(fn,.02).state,'timeout'); self.assertTrue(entered.is_set()); self.clock[0]=10
        with patch('orbit.core.com_lane.Thread.start',side_effect=RuntimeError('synthetic')):
            self.assertEqual(lane.read(lambda:'bad',.1).state,'error')
        self.assertIsNotNone(lane._retired); self.assertEqual(lane.read(lambda:'fresh',.5).value,'fresh'); release.set()


class ChromeSnapshotBudgetTests(unittest.TestCase):
    from tests.test_chrome_sync import SnapshotTests
    setUp = SnapshotTests.setUp

    def test_quarantined_chrome_snapshot_cannot_duplicate_raw_copy(self):
        from orbit.collectors import details
        from orbit.core.privacy import Rules
        from orbit.core.db import connection
        entered,release=threading.Event(),threading.Event()
        original=details._snapshot_chrome
        errors=[]; outcomes=[]
        def snapshot(*args,**kwargs):
            entered.set()
            if not release.wait(5): raise RuntimeError('Test gate expired')
            return original(*args,**kwargs)
        def first():
            try: outcomes.append(details.prepare_chrome(self.db,self.source,Rules()))
            except Exception as exc: errors.append(exc)
        with patch.object(details,'_snapshot_chrome',side_effect=snapshot) as copy:
            t=threading.Thread(target=first,daemon=True); t.start()
            try:
                self.assertTrue(entered.wait(1))
                with self.assertRaisesRegex(ValueError,'copie Chrome est déjà en cours'):
                    details.prepare_chrome(self.db,self.source,Rules())
                copy.assert_called_once()
            finally:
                release.set(); t.join(3)
            self.assertFalse(t.is_alive()); self.assertFalse(errors); self.assertEqual(len(outcomes),1)
            self.assertIsNotNone(details.prepare_chrome(self.db,self.source,Rules()).batch)
        with connection(self.db) as c: self.assertEqual(c.execute('SELECT count(*) FROM events').fetchone()[0],0)

    def test_chrome_snapshot_lock_released_after_exception(self):
        from orbit.collectors import details
        from orbit.core.privacy import Rules
        with patch.object(details,'_snapshot_chrome',side_effect=OSError('synthetic')):
            with self.assertRaises(OSError): details.prepare_chrome(self.db,self.source,Rules())
        self.assertIsNotNone(details.prepare_chrome(self.db,self.source,Rules()).batch)
