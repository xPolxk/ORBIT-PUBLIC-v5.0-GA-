"""Synthetic regression tests for cancellation, read-only delivery and aggregate export."""
from datetime import datetime, date
from pathlib import Path
import json
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from orbit.core import intelligence as I, history, storage
from orbit.core.db import connection
from orbit.core.manual_reader import ManualReader, Task
from orbit.core.privacy import Rules
from orbit.collectors import live, details


class ReadOnlyLane(unittest.TestCase):
    def setUp(self):
        self.reader=ManualReader(); self.addCleanup(self.reader.close,1)
    def drain(self, valid, admit):
        deadline=time.monotonic()+2
        while self.reader.busy and time.monotonic()<deadline:
            self.reader.poll(valid,admit); time.sleep(.002)
        self.assertFalse(self.reader.busy)
    def test_owner_delivery_does_not_use_writer(self):
        owner=threading.get_ident(); seen=[]; commit=Mock(); admit=Mock()
        def done(value): seen.append((value,threading.get_ident(),self.reader.busy))
        self.assertTrue(self.reader.submit(Task('db',Rules(),threading.get_ident,commit,done,Mock(),read_only=True)))
        self.drain(lambda _:True,admit)
        self.assertEqual(len(seen),1); self.assertNotEqual(seen[0][0],owner)
        self.assertEqual(seen[0][1:],(owner,False)); admit.assert_not_called(); commit.assert_not_called()
    def test_invalidation_cancels_running_read(self):
        cancel=threading.Event(); started=threading.Event(); done=Mock(); failed=Mock(); admit=Mock()
        self.addCleanup(cancel.set)
        def read(): started.set(); cancel.wait(2); return 'sensitive fixture'
        self.assertTrue(self.reader.submit(Task('db',Rules(),read,Mock(),done,failed,cancel=cancel.set,read_only=True)))
        self.assertTrue(started.wait(1)); self.reader.invalidate(); self.assertTrue(cancel.is_set())
        self.drain(lambda _:True,admit); done.assert_not_called(); failed.assert_not_called(); admit.assert_not_called()
    def test_changed_rules_cancel_before_result(self):
        cancel=threading.Event(); started=threading.Event(); done=Mock(); admit=Mock()
        self.addCleanup(cancel.set)
        def read(): started.set(); cancel.wait(2); return 42
        self.reader.submit(Task('db',Rules(),read,Mock(),done,Mock(),cancel=cancel.set,read_only=True))
        self.assertTrue(started.wait(1)); self.reader.poll(lambda _:False,admit)
        self.assertTrue(cancel.is_set()); self.drain(lambda _:False,admit); done.assert_not_called(); admit.assert_not_called()


class EngineHardening(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup); self.db=Path(temp.name)/'synthetic.db'
        storage.migrate_db(self.db); t=datetime(2026,12,9,12).timestamp()
        self.req=I.parse('tout 7 jours',date(2026,12,9))
        with connection(self.db) as c:
            c.executemany('INSERT INTO events(shortcut_path,event_time,source,category,target_path,display_name) VALUES(?,?,?,?,?,?)',[(str(i),t-i,live.SOURCE if i%2 else details.CHROME,live.APP if i%2 else details.CAT_WEB,r'C:\Synthetic\a.exe' if i%2 else 'https://example.test','fixture') for i in range(300)])
    def test_aggregate_fast_path_identical_and_no_graph(self):
        expected=I.aggregate(I.investigate(self.db,self.req)); dest=self.db.with_name('report.json')
        with patch.object(I.correlation.Associations,'observe',side_effect=AssertionError('unused graph')):
            self.assertEqual(I.export_report(self.db,dest,self.req),300)
        self.assertEqual(json.loads(dest.read_text()),expected)
    def test_cancel_during_scan_and_retry(self):
        calls=[0]
        def cancelled(): calls[0]+=1; return calls[0]>=5
        with self.assertRaises(history.QueryCancelled): I.investigate(self.db,self.req,cancelled=cancelled)
        self.assertEqual(I.investigate(self.db,self.req)['current']['records'],300)
    def test_overlong_paths_not_normalized(self):
        with connection(self.db) as c: c.execute('UPDATE events SET target_path=?',('C:\\Synthetic\\'+'x'*5000,))
        with patch.object(I.volume_probe,'probe_path',side_effect=AssertionError('oversized graph input')):
            report=I.investigate(self.db,self.req)
        self.assertEqual(report['current']['records'],300); self.assertFalse(report['current']['nodes'])
    def test_ui_passes_real_cancel_token(self):
        from tests import qt_stubs
        from orbit.ui import main
        window=Mock(); window._collection_paused=False; window.worker_idle.return_value=True
        with patch.object(storage,'DB_PATH',self.db),patch.object(main.QInputDialog,'getText',return_value=('tout 2026-12-09',True)):
            main.MainWindow.intelligence_workspace.__wrapped__(window)
        call=window._explorer_preview.call_args; call.kwargs['cancel']()
        with self.assertRaises(history.QueryCancelled): call.args[1]()
