"""Bounded search equivalence and WAL export concurrency on synthetic data."""
import csv
import sqlite3
import tempfile
import threading
import time
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from orbit.core import history, storage
from orbit.core.db import connection
from orbit.core.worker import SerialWorker
from tests.test_worker import wait


class SearchTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.db=Path(tmp.name)/'synthetic.db'
        self.now=1796626800
        with patch.object(storage,'DB_PATH',self.db): storage.ensure_db()
        with connection(self.db) as c:
            c.executemany('INSERT INTO events(shortcut_path,event_time,source,display_name,manual_archived,category,note) VALUES(?,?,?,?,?,?,?)',
                [(str(i),0 if i%7==0 else self.now-i%31,'synthetic',('Straße %_x' if i<9 else 'Common')+str(i),i%3==0,'A' if i%2 else 'B','literal cross' if i<3 else '') for i in range(600)])

    def compare(self,filters,cap):
        today=date(2026,12,7); clause,params=history.where(filters,today,self.now)
        with connection(self.db,readonly=True) as c:
            history.setup_search(c)
            reference=c.execute('SELECT '+history.COLUMNS+', id FROM events'+clause+' ORDER BY event_time DESC,id DESC',params).fetchall()
        with patch.object(history,'RARE_MATCH_CAP',cap):
            for page,size in [(-1,4),(0,1),(1,4),(10000,4),(0,2000)]:
                rows,count,actual,total,_=history.query_page(self.db,filters,page,size,today,now=self.now,include_ids=True)
                expected_page=max(0,min(page,max(0,(len(reference)-1)//size)))
                self.assertEqual((rows,count,actual,total),(reference[expected_page*size:(expected_page+1)*size],len(reference),expected_page,600))

    def test_exact_cap_and_fallback(self):
        self.compare(history.Filters(term='STRASSE %_X'),9)
        self.compare(history.Filters(term='STRASSE %_X'),8)
        self.compare(history.Filters(term='Common'),8)

    def test_filters_and_unicode_semantics(self):
        for f in (history.Filters(term='STRASSE %_X',scope=history.SCOPE_ARCHIVE),history.Filters(term='Straße',category='A'),history.Filters(term='Common',period=history.UNKNOWN_DATE),history.Filters(term='Common',scope=history.SCOPE_RECENT),history.Filters(term='strasse',source='absent'),history.Filters(term='absent'),history.Filters(term='literal cross')):
            self.compare(f,4096); self.compare(f,2)

    def test_rare_probe_keeps_source_bytes(self):
        before=self.db.read_bytes(); history.query_page(self.db,history.Filters(term='Straße')); self.assertEqual(before,self.db.read_bytes())


class ExportTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name); self.db=self.root/'synthetic.db'; self.dest=self.root/'result.csv'
        with patch.object(storage,'DB_PATH',self.db): storage.ensure_db()
        with connection(self.db) as c:
            c.executemany('INSERT INTO events(shortcut_path,event_time,source,display_name,target_path,note) VALUES(?,?,?,?,?,?)',((str(i),1700000000+i,'synthetic',f'Name {i}',f'C:\\Private\\{i}.txt','private') for i in range(400)))

    def test_delete_mode_rejects_parallel_and_preserves_old_csv(self):
        self.dest.write_text('old')
        with self.assertRaises(RuntimeError): history.export_filtered(self.db,self.dest,history.Filters(),require_wal=True)
        self.assertEqual(self.dest.read_text(),'old'); self.assertFalse(list(self.root.glob('.orbit-export-*')))

    def test_wal_writer_runs_during_export_with_consistent_snapshot(self):
        with connection(self.db) as c: self.assertEqual(c.execute('PRAGMA journal_mode=WAL').fetchone()[0],'wal')
        entered=threading.Event(); release=threading.Event(); worker=SerialWorker()
        def progress(n):
            if n==200:
                entered.set(); release.wait(3)
        try:
            worker.submit('csv',lambda:history.export_filtered(self.db,self.dest,history.Filters(),require_wal=True,anonymize=True,progress=progress))
            self.assertTrue(entered.wait(2))
            # Same database, distinct SQLite connection, no private snapshot copy.
            with connection(self.db,existing=True,timeout=.5) as con:
                con.execute('INSERT INTO events(shortcut_path,event_time,source) VALUES(?,?,?)',('new',1800000000,'synthetic'))
            release.set(); result=wait(worker); self.assertIsNone(result.error); self.assertEqual(result.value,400)
            with self.dest.open(encoding='utf-8-sig',newline='') as stream: rows=list(csv.reader(stream,delimiter=';'))[1:]
            self.assertEqual(len(rows),400); self.assertTrue(all(not r[1] and not r[2] and not r[6] for r in rows))
            with connection(self.db,readonly=True) as con: self.assertEqual(con.execute('SELECT count(*) FROM events').fetchone()[0],401)
        finally:
            release.set()
            if worker.busy: wait(worker)
            worker.close()

    def test_cancel_parallel_export_keeps_old_destination(self):
        with connection(self.db) as con: con.execute('PRAGMA journal_mode=WAL')
        self.dest.write_text('old'); cancel=threading.Event()
        with self.assertRaises(history.ExportCancelled):
            history.export_filtered(self.db,self.dest,history.Filters(),require_wal=True,cancelled=cancel.is_set,progress=lambda n:cancel.set())
        self.assertEqual(self.dest.read_text(),'old'); self.assertFalse(list(self.root.glob('.orbit-export-*')))

    def test_cancel_before_open(self):
        with patch.object(history,'connection') as con:
            with self.assertRaises(history.ExportCancelled): history.export_filtered(self.db,self.dest,history.Filters(),cancelled=lambda:True)
            con.assert_not_called()
        self.assertFalse(self.dest.exists())


class ExportBridgeTests(unittest.TestCase):
    def test_parallel_result_and_quit_acknowledgement(self):
        from tests import qt_stubs
        from orbit.ui import main, data_controller
        entered=threading.Event(); release=threading.Event(); success=Mock(); failure=Mock()
        w=SimpleNamespace(_export_worker=None,_export_callbacks=None,status=Mock(),_quitting=True,_session_ending=False,close=Mock())
        def work(): entered.set(); release.wait(2); return 42
        try:
            main.MainWindow.start_parallel_export(w,work,success,failure)
            self.assertTrue(entered.wait(1)); main.MainWindow.process_parallel_export(w); w.close.assert_not_called()
            release.set(); deadline=time.monotonic()+3
            while w._export_worker is not None and time.monotonic()<deadline:
                main.MainWindow.process_parallel_export(w); time.sleep(.005)
            success.assert_called_once_with(42); failure.assert_not_called(); w.close.assert_called_once()
        finally:
            release.set()
            if w._export_worker is not None: wait(w._export_worker); w._export_worker.close()

    def test_parallel_export_blocks_manual_mutating_operations(self):
        from tests import qt_stubs
        from orbit.ui import main, data_controller
        w=SimpleNamespace(_quitting=False,_export_cancel=threading.Event(),_worker=SimpleNamespace(busy=False),_pending_stop=False,status=Mock())
        self.assertFalse(main.MainWindow.worker_idle(w)); w._export_cancel=None
        self.assertTrue(main.MainWindow.worker_idle(w))

    def test_worker_start_failure_returns_error_to_cleanup(self):
        from tests import qt_stubs
        from orbit.ui import main, data_controller
        w=SimpleNamespace(_export_worker=None,_export_callbacks=None,status=Mock())
        success=Mock(); failure=Mock()
        error=RuntimeError('synthetic worker failure')
        with patch.object(data_controller,'SerialWorker',side_effect=error):
            main.MainWindow.start_parallel_export(w,lambda:0,success,failure)
        failure.assert_called_once_with(error); success.assert_not_called(); self.assertIsNone(w._export_worker)
