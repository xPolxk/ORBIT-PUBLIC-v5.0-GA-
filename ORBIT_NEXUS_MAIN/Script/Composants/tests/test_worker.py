import threading
import time
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from orbit.core.worker import SerialWorker, WorkerInitializationError
from orbit.core.db import connection
from orbit.core.usage import IntervalBuffer
from orbit.core import analytics


def wait(worker):
    deadline=time.monotonic()+3
    while time.monotonic()<deadline:
        result=worker.poll()
        if result is not None: return result
        time.sleep(.005)
    raise AssertionError('worker timeout')


class WorkerTests(unittest.TestCase):
    def test_serial_and_bounded_no_gui_wait(self):
        entered=threading.Event(); release=threading.Event(); init=[]; done=[]
        worker=SerialWorker(lambda:init.append(threading.get_ident()),lambda:done.append(threading.get_ident()))
        def task():
            entered.set(); release.wait(2); return threading.get_ident()
        try:
            self.assertTrue(worker.submit('scan',task)); self.assertTrue(entered.wait(1))
            self.assertFalse(worker.submit('tick',lambda:0)); self.assertFalse(worker.close())
            self.assertIsNone(worker.poll()); release.set()
            result=wait(worker); self.assertIsNone(result.error)
            self.assertEqual(result.value,init[0]); self.assertNotEqual(result.value,threading.get_ident())
        finally:
            release.set()
            if worker.busy: wait(worker)
            self.assertTrue(worker.close())
        self.assertEqual(init,done); self.assertFalse(worker.submit('late',lambda:0))
    def test_error_propagates_and_next_job_recovers(self):
        worker=SerialWorker(logger=Mock())
        try:
            def fail(): raise OSError('disk')
            worker.submit('fail',fail); self.assertIsInstance(wait(worker).error,OSError)
            worker.submit('ok',lambda:42); self.assertEqual(wait(worker).value,42)
        finally: worker.close()
    def test_init_failure_refuses_work_and_allows_close(self):
        init=Mock(side_effect=RuntimeError('COM')); finalize=Mock(); work=Mock()
        worker=SerialWorker(init,finalize,Mock())
        worker.submit('scan',work)
        self.assertIsInstance(wait(worker).error,WorkerInitializationError)
        work.assert_not_called(); self.assertTrue(worker.close()); finalize.assert_not_called()
    def test_flush_barrier_and_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/'activity.db'
            with connection(db) as con: analytics.ensure_schema(con)
            buf=IntervalBuffer(lambda:db,analytics.record_intervals)
            worker=SerialWorker()
            try:
                worker.submit('sample',lambda:buf('s','a',1,2)); wait(worker)
                worker.submit('stop',buf.flush); self.assertIsNone(wait(worker).error)
                with connection(db) as con: self.assertEqual(con.execute('SELECT start,end FROM usage_spans').fetchall(),[(1.,2.)])
            finally: worker.close()
