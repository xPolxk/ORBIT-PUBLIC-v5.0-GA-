"""CPU/RAM contracts: laziness, owner-thread wakeups, no lost work or changed consent."""
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tests import qt_stubs
from orbit.core import worker, history_reader, reference_sync, chrome_sync, privacy
from orbit.collectors import details
from orbit.ui import polling, main, workspace
from orbit.ui.process_view import ProcessViewMixin


def wait(w):
    deadline=time.monotonic()+2
    while time.monotonic()<deadline:
        result=w.poll()
        if result is not None:
            return result
        time.sleep(.005)
    raise AssertionError('Worker non acquitté')


class LazyWorkerTests(unittest.TestCase):
    def test_unused_worker_closes_without_initializing_or_finalizing(self):
        initialize,finalize=Mock(),Mock()
        w=worker.SerialWorker(initialize,finalize,lazy=True)
        self.assertIsNone(w._thread)
        self.assertIsNone(w.poll())
        self.assertTrue(w.close()); self.assertTrue(w.close())
        self.assertFalse(w.submit('too late',Mock()))
        initialize.assert_not_called(); finalize.assert_not_called()

    def test_lazy_first_job_starts_single_thread_and_reuses_it(self):
        init,finish=[],[]
        w=worker.SerialWorker(lambda:init.append(threading.get_ident()),lambda:finish.append(threading.get_ident()),lazy=True)
        try:
            self.assertTrue(w.submit('first',threading.get_ident))
            self.assertFalse(w.submit('duplicate',lambda:None))
            first=wait(w).value; t=w._thread
            self.assertTrue(w.submit('second',threading.get_ident)); self.assertEqual(wait(w).value,first)
            self.assertIs(w._thread,t); self.assertEqual(init,[first]); self.assertNotEqual(first,threading.get_ident())
        finally:
            if w.busy: wait(w)
            self.assertTrue(w.close())
        self.assertEqual(init,finish)

    def test_failed_thread_start_does_not_accept_or_queue_job(self):
        w=worker.SerialWorker(lazy=True); work=Mock(return_value=4)
        try:
            with patch.object(worker.Thread,'start',side_effect=RuntimeError('synthetic')):
                with self.assertRaises(RuntimeError): w.submit('failed launch',work)
            self.assertFalse(w.busy); self.assertIsNone(w._thread); self.assertTrue(w._jobs.empty())
            work.assert_not_called(); self.assertTrue(w.submit('retry',work)); self.assertEqual(wait(w).value,4)
            work.assert_called_once()
        finally:
            self.assertTrue(w.close())

    def test_optional_readers_have_no_threads_until_requested(self):
        readers=[history_reader.HistoryReader(), history_reader.LatestReader(lambda *_:1),reference_sync.ReferenceReader()]
        try:
            self.assertIsNone(readers[0]._worker._thread); self.assertIsNone(readers[1]._worker._thread)
            self.assertIsNone(readers[2].worker._thread)
            self.assertTrue(readers[1].request('synthetic')); self.assertIsNotNone(readers[1]._worker._thread)
            deadline=time.monotonic()+2
            while readers[1].busy and time.monotonic()<deadline:
                readers[1].poll(); time.sleep(.005)
            self.assertFalse(readers[1].busy)
        finally:
            for r in readers: self.assertTrue(r.close())


class Timer:
    def __init__(self,interval=polling.ACTIVE_MS): self.ms=interval; self.changes=[]
    def interval(self): return self.ms
    def setInterval(self,ms): self.ms=ms; self.changes.append(ms)


class PollingTests(unittest.TestCase):
    def fixture(self):
        w=SimpleNamespace(worker_timer=Timer(),_worker=worker.SerialWorker(lazy=True),_job_callback=None,_job_error=None,
            _pending_stop=False,_pending_scan=None,_export_cancel=None,_quitting=False,_chrome_schedule=chrome_sync.Schedule(),
            maybe_sync_chrome=Mock(),process_chrome_reader=Mock(),process_history_reader=Mock(),process_analytics_reader=Mock(),
            poll_process_snapshot=Mock(),status=Mock())
        self.addCleanup(self.close,w._worker)
        return w
    def close(self,w):
        if w.busy: wait(w)
        self.assertTrue(w.close())

    def test_idle_avoids_reader_and_writer_polls_and_chrome_scheduling(self):
        w=self.fixture()
        w._history_reader=w._analytics_reader=w._process_reader=SimpleNamespace(busy=False)
        with patch.object(w._worker,'poll',wraps=w._worker.poll) as read:
            for _ in range(10): main.MainWindow.process_worker(w)
        read.assert_not_called(); w.maybe_sync_chrome.assert_not_called(); w.process_history_reader.assert_not_called()
        w.process_analytics_reader.assert_not_called(); w.poll_process_snapshot.assert_not_called()
        self.assertEqual(w.worker_timer.changes,[500])

    def test_real_writer_wakes_and_returns_to_idle_after_acknowledgement(self):
        w=self.fixture(); complete=Mock(); entered=threading.Event(); release=threading.Event()
        def task(): entered.set(); release.wait(2); return 42
        main.MainWindow.process_worker(w)
        try:
            self.assertTrue(main.MainWindow.submit_job(w,'job',task,complete)); self.assertTrue(entered.wait(1))
            self.assertEqual(w.worker_timer.ms,polling.ACTIVE_MS)
            main.MainWindow.process_worker(w); self.assertEqual(w.worker_timer.changes,[500,polling.ACTIVE_MS])
        finally: release.set()
        deadline=time.monotonic()+2
        while w._worker.busy and time.monotonic()<deadline:
            main.MainWindow.process_worker(w); time.sleep(.005)
        complete.assert_called_once_with(42); self.assertEqual(w.worker_timer.changes,[500,polling.ACTIVE_MS,500])
        w.maybe_sync_chrome.assert_called_once()

    def test_active_read_or_pending_barrier_keeps_fast_polling(self):
        for name,value in (('_history_reader',SimpleNamespace(busy=True)),('_analytics_reader',SimpleNamespace(busy=True)),
                           ('_process_reader',SimpleNamespace(busy=True)),('_chrome_reader',SimpleNamespace(busy=True)),
                           ('_export_worker',SimpleNamespace(busy=True)),('_chrome_request',('synthetic',)),('_pending_stop',True),('_pending_scan','manual')):
            w=SimpleNamespace(**{name:value}); self.assertTrue(polling.pending(w),name)
        self.assertFalse(polling.pending(SimpleNamespace()))

    def test_analysis_submission_wakes_without_rearming_on_replacement(self):
        req=SimpleNamespace(mode='stats'); w=SimpleNamespace(worker_timer=Timer(500),_analytics_reader=Mock(),_quitting=False,current_view='stats')
        w._analytics_reader.request.return_value=True
        self.assertTrue(main.MainWindow.request_analysis(w,req)); self.assertTrue(main.MainWindow.request_analysis(w,req))
        self.assertEqual(w.worker_timer.changes,[polling.ACTIVE_MS])
        w.current_view='timeline'; self.assertFalse(main.MainWindow.request_analysis(w,req))
        self.assertEqual(w._analytics_reader.request.call_count,2)

    def test_process_snapshot_wakes_only_if_accepted(self):
        reader=Mock(); reader.busy=False; reader.submit.return_value=True
        w=SimpleNamespace(worker_timer=Timer(500),_process_reader=reader,_quitting=False,_collection_paused=False,process_status=Mock())
        ProcessViewMixin.refresh_processes(w); self.assertEqual(w.worker_timer.changes,[polling.ACTIVE_MS])
        reader.submit.return_value=False; w.worker_timer=Timer(500)
        ProcessViewMixin.refresh_processes(w); self.assertEqual(w.worker_timer.changes,[])

    def test_reference_scheduler_skips_inactive_and_not_due_paths(self):
        reader=reference_sync.ReferenceReader(); self.addCleanup(reader.close)
        w=SimpleNamespace(_reference_reader=reader,_vlc_auto=False,_steam_path=None,reference_allowed=Mock(return_value=True),reference_path=Mock(),_worker=SimpleNamespace(busy=False),_vlc_next=500.,_steam_next=500.)
        workspace.WorkspaceMixin.maybe_sync_vlc(w); w.reference_path.assert_not_called()
        w._vlc_auto=True
        with patch('time.monotonic',return_value=499.): workspace.WorkspaceMixin.maybe_sync_vlc(w)
        w.reference_path.assert_not_called(); self.assertIsNone(reader.worker._thread)


class StreamingChromeTests(unittest.TestCase):
    def test_iterator_only_reads_page_plus_one_and_boundary_includes_rejected_row(self):
        stamp=details.EPOCH_US+1700000000000000; seen=[]
        def rows():
            for i,raw in ((9,'https://example.test/a?token=secret'),(8,'file:///private'),(7,'https://example.test/next'),(6,'https://example.test/never')):
                seen.append(i); yield i,stamp,raw
        batch,boundary=details._prepare_records(Path('History'),rows(),2)
        self.assertEqual(seen,[9,8,7]); self.assertEqual((batch.found,batch.ignored,batch.limited),(2,1,True)); self.assertEqual(boundary,(stamp,8))
        self.assertEqual(len(batch.rows),1); self.assertEqual(batch.rows[0][1],'https://example.test'); self.assertNotIn('secret',repr(batch))
        self.assertEqual(batch.rows[0][0],details._key(details.CHROME,'history',9,stamp,'https://example.test/a'))

    def test_page_exactly_limit_is_complete_and_empty_page_has_no_boundary(self):
        stamp=details.EPOCH_US+1700000000000000
        batch,boundary=details._prepare_records(Path('History'),iter([(1,stamp,'https://example.test/')]),1)
        self.assertFalse(batch.limited); self.assertEqual(boundary,(stamp,1))
        batch,boundary=details._prepare_records(Path('History'),iter(()),1)
        self.assertEqual(batch,details.ChromeBatch((),0,0,False)); self.assertIsNone(boundary)

    def test_legacy_normalization_once_per_consumed_row(self):
        raw='https://example.test/a?secret=1'; stamp=details.EPOCH_US+1700000000000000
        with patch.object(details,'_legacy_url',wraps=details._legacy_url) as normalize:
            batch,_=details._prepare_records(Path('History'),iter([(1,stamp,raw),(2,stamp,raw),(3,stamp,raw)]),2)
        self.assertEqual(normalize.call_count,2); self.assertEqual(batch.found,2)


class ExclusionBudgetTests(unittest.TestCase):
    def test_no_folder_rules_skip_path_normalization(self):
        with patch.object(privacy.ntpath,'normpath',side_effect=AssertionError('unnecessary')):
            self.assertFalse(privacy.Rules().excludes(r'C:\Apps\app.exe'))
            rules=privacy.Rules(frozenset({'app.exe'}))
            self.assertTrue(rules.excludes(r'C:\Apps\APP.EXE')); self.assertTrue(rules.excludes('', 'APP.EXE'))
            self.assertFalse(rules.excludes(r'C:\Apps\other.exe')); self.assertFalse(rules.excludes(''))

    def test_folder_rules_still_fail_closed_for_unknown_and_aliases(self):
        rules=privacy.Rules.parse('dossier:C:\\Private')
        self.assertTrue(rules.excludes('')); self.assertTrue(rules.excludes(r'C:\Private\x.txt'))
        self.assertTrue(rules.excludes(r'C:\PRIVAT~1\x.txt')); self.assertFalse(rules.excludes(r'C:\Public\x.txt'))
