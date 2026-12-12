import time
import threading
import unittest
from unittest.mock import Mock
from tests import qt_stubs
from orbit.ui.main import MainWindow
from orbit.core.worker import SerialWorker
from orbit.core.controller import Command
from types import SimpleNamespace


class WindowBridgeTests(unittest.TestCase):
    def test_pending_stop_precedes_coalesced_scan(self):
        # Use actual serial worker and actual scheduling methods, not a mock queue.
        worker=SerialWorker(); release=threading.Event(); entered=threading.Event()
        class Bridge:
            submit_job=MainWindow.submit_job
            process_worker=MainWindow.process_worker
        w=Bridge(); w._worker=worker; w._job_callback=w._job_error=None
        w._pending_stop=True; w._pending_user_stop=True; w._pending_scan='manual'; w._quitting=False
        w._export_cancel=None; w.status=Mock(); w.stop_live=Mock(); w.request_scan=Mock()
        def task(): entered.set(); release.wait(2); return 42
        callback=Mock()
        try:
            self.assertTrue(w.submit_job('scan',task,callback)); self.assertTrue(entered.wait(1))
            w.process_worker(); w.stop_live.assert_not_called()
            release.set(); deadline=time.monotonic()+3
            while worker.busy and time.monotonic()<deadline:
                w.process_worker(); time.sleep(.005)
            callback.assert_called_once_with(42); w.stop_live.assert_called_once_with(user=True)
            w.request_scan.assert_not_called(); self.assertEqual(w._pending_scan,'manual')
            w.process_worker(); w.request_scan.assert_called_once_with('manual')
        finally:
            release.set()
            deadline=time.monotonic()+3
            while worker.busy and time.monotonic()<deadline:
                worker.poll(); time.sleep(.005)
            worker.close()

    def test_pause_prevents_new_scan_and_observation(self):
        w=SimpleNamespace(_quitting=False,_collection_paused=True,collector=Mock(),_worker=Mock(),_pending_stop=False,submit_job=Mock())
        MainWindow.request_scan(w,'manual'); MainWindow.poll_live(w)
        w.submit_job.assert_not_called(); w.collector.tick.assert_not_called()
