"""P2: real SQLite, bounded cancellation, and no stale view admission."""
import tempfile
import threading
import time
import sqlite3
import unittest
from pathlib import Path
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock, patch

from orbit.core import history, storage, chrome_sync
from orbit.core.db import connection
from orbit.core.history_reader import HistoryReader, Request, Outcome


def wait_result(reader):
    until=time.monotonic()+3
    while time.monotonic()<until:
        result=reader.poll()
        if result is not None:
            return result
        time.sleep(.005)
    raise AssertionError('history reader timeout')


class ReadOnlyTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name); self.db=self.root/'activity.db'
        with patch.object(storage,'DB_PATH',self.db): storage.ensure_db()
        with connection(self.db) as c:
            c.executemany('INSERT INTO events(shortcut_path,event_time,source,display_name) VALUES(?,?,?,?)',
                          ((str(i),1700000000+i,'synthetic',f'File {i}') for i in range(5000)))

    def test_missing_database_read_does_not_create(self):
        missing=self.root/'missing.db'
        with self.assertRaises(sqlite3.OperationalError): history.query_page(missing,history.Filters())
        self.assertFalse(missing.exists())

    def test_missing_database_export_does_not_create_or_replace(self):
        missing=self.root/'missing.db'; dest=self.root/'old.csv'; dest.write_text('keep')
        with self.assertRaises(FileNotFoundError): history.export_filtered(missing,dest,history.Filters())
        self.assertFalse(missing.exists()); self.assertEqual(dest.read_text(),'keep')

    def test_readonly_search_preserves_bytes_and_counts(self):
        before=self.db.read_bytes()
        rows,count,page,total,_=history.query_page(self.db,history.Filters(term='File 4999'),include_ids=True)
        self.assertEqual((len(rows),count,page,total),(1,1,0,5000))
        self.assertEqual(rows[0][3],'File 4999'); self.assertEqual(self.db.read_bytes(),before)

    def test_cancel_before_open(self):
        with patch.object(history,'connection') as con:
            with self.assertRaises(history.QueryCancelled): history.query_page(self.db,history.Filters(),cancelled=lambda:True)
            con.assert_not_called()

    def test_cancel_during_real_sqlite_query(self):
        calls=0
        def cancelled():
            nonlocal calls
            calls+=1; return calls>=5
        with self.assertRaises(history.QueryCancelled): history.query_page(self.db,history.Filters(term='absent'),cancelled=cancelled)
        self.assertGreaterEqual(calls,5)
        with connection(self.db) as c:
            self.assertEqual(c.execute('PRAGMA quick_check').fetchone(),('ok',))
            c.execute('INSERT INTO events(shortcut_path,event_time,source) VALUES(?,?,?)',('after',1,'x'))

    def test_real_thread_search_then_write(self):
        reader=HistoryReader(); self.addCleanup(reader.close)
        req=Request(self.db,history.Filters(term='File 4999'),0,time.time(),date.today())
        self.assertTrue(reader.request(req)); outcome=wait_result(reader)
        self.assertIsNone(outcome.error); self.assertEqual(outcome.value[1],1)
        self.assertFalse(reader.busy)
        with connection(self.db) as c:
            c.execute('INSERT INTO events(shortcut_path,event_time,source) VALUES(?,?,?)',('after',1,'x'))
        self.assertTrue(reader.close())


class QueueTests(unittest.TestCase):
    def req(self, term): return Request(Path('fake.db'),history.Filters(term=term),0,1,date(2026,1,1))

    def test_latest_request_only_even_if_old_read_ignores_cancel(self):
        entered=threading.Event(); release=threading.Event(); called=[]; cancelled=[]
        def query(db,filters,page,**kw):
            called.append(filters.term)
            if filters.term=='first':
                entered.set(); release.wait(2); cancelled.append(kw['cancelled']())
            return filters.term
        reader=HistoryReader(query)
        try:
            reader.request(self.req('first')); self.assertTrue(entered.wait(1))
            reader.request(self.req('middle')); reader.request(self.req('latest')); release.set()
            self.assertEqual(wait_result(reader).value,'latest')
            self.assertEqual(called,['first','latest']); self.assertEqual(cancelled,[True]); self.assertFalse(reader.busy)
        finally:
            release.set(); reader.close()

    def test_invalidated_result_never_delivered(self):
        entered=threading.Event(); release=threading.Event()
        def query(*args,**kw): entered.set(); release.wait(2); return 'old'
        reader=HistoryReader(query)
        try:
            reader.request(self.req('old')); self.assertTrue(entered.wait(1)); reader.invalidate(); release.set()
            deadline=time.monotonic()+3
            while reader.busy and time.monotonic()<deadline:
                self.assertIsNone(reader.poll()); time.sleep(.005)
            self.assertFalse(reader.busy)
        finally: release.set(); reader.close()

    def test_error_then_success(self):
        query=Mock(side_effect=[OSError('synthetic'),42]); reader=HistoryReader(query)
        try:
            reader.request(self.req('bad')); self.assertIsInstance(wait_result(reader).error,OSError)
            reader.request(self.req('good')); self.assertEqual(wait_result(reader).value,42)
        finally: reader.close()

    def test_close_rejects_late_request(self):
        reader=HistoryReader(); self.assertTrue(reader.close()); self.assertFalse(reader.request(self.req('late')))


class UiBridgeTests(unittest.TestCase):
    def window(self, req):
        return SimpleNamespace(_history_reader=Mock(poll=Mock(return_value=Outcome(req,'result'))),
            _quitting=False,_modal_barrier=False,active_filters=Mock(return_value=req.filters),current_page=req.page,
            present_history=Mock(),history_read_failed=Mock())

    def test_stale_database_filter_and_page_are_rejected(self):
        from tests import qt_stubs
        from orbit.ui import main
        req=Request(Path('old.db'),history.Filters(term='a'),2,1,date(2026,1,1))
        with patch.object(main.QApplication,'activeModalWidget',return_value=None),patch.object(main.QApplication,'activePopupWidget',return_value=None):
            w=self.window(req)
            with patch.object(storage,'DB_PATH',Path('new.db')): main.MainWindow.process_history_reader(w)
            with patch.object(storage,'DB_PATH',req.db):
                w.active_filters.return_value=history.Filters(term='b'); main.MainWindow.process_history_reader(w)
                w.active_filters.return_value=req.filters; w.current_page=3; main.MainWindow.process_history_reader(w)
            w.present_history.assert_not_called()

    def test_current_result_applied_with_original_date_and_cutoff(self):
        from tests import qt_stubs
        from orbit.ui import main
        req=Request(Path('db'),history.Filters(),0,1,date(2026,1,1)); w=self.window(req)
        with patch.object(storage,'DB_PATH',req.db),patch.object(main.QApplication,'activeModalWidget',return_value=None),patch.object(main.QApplication,'activePopupWidget',return_value=None):
            main.MainWindow.process_history_reader(w)
        w.present_history.assert_called_once_with('result',req.filters,req.now,req.today)

    def test_modal_defers_read_result(self):
        from tests import qt_stubs
        from orbit.ui import main
        req=Request(Path('db'),history.Filters(),0,1,date(2026,1,1)); w=self.window(req); w._modal_barrier=True
        main.MainWindow.process_history_reader(w); w._history_reader.poll.assert_not_called()

    def test_no_selection_actions_during_pending_read(self):
        from tests import qt_stubs
        from orbit.ui import main
        w=SimpleNamespace(_history_reader=Mock(),_displayed_filters=None,tree=Mock())
        self.assertEqual(main.MainWindow.selected_event_ids(w),[]); w.tree.selectedItems.assert_not_called()

    def test_pause_discards_accepted_startup_without_counting_failure(self):
        s=chrome_sync.Schedule(chrome_sync.Settings(chrome_sync.STARTUP,'Default'))
        s.accepted(0); self.assertFalse(s.due(1,live=False)); s.discarded()
        self.assertFalse(s.due(2,live=False,paused=True)); self.assertTrue(s.due(3,live=False)); self.assertEqual(s.startup_failures,0)

    def test_gpu_evidence_allowlist_no_private_paths(self):
        from scripts.odk_core.report import safe_evidence
        raw='C:\\Users\\PRIVATE\\odk_gpu.ps1\nFullyQualifiedErrorId : UnauthorizedAccess\nPSSecurityException\nPRIVATE'
        self.assertEqual(safe_evidence('gpu',raw),{'powershell_error_ids':['PSSecurityException','UnauthorizedAccess']})

    def test_auto_refresh_does_not_cancel_active_search(self):
        from orbit.ui import main
        w=SimpleNamespace(_history_reader=SimpleNamespace(busy=True),refresh_table=Mock())
        main.MainWindow.refresh_automatic(w); w.refresh_table.assert_not_called()

    def test_freeze_discards_auto_refresh_and_keeps_valid_view(self):
        from orbit.ui import main
        f=history.Filters(term='old')
        w=SimpleNamespace(_history_reader=Mock(),_history_pending_auto=True,_displayed_filters=f,pause_view=Mock(),status=Mock())
        main.MainWindow.set_view_paused(w,True)
        self.assertTrue(w.view_paused); w._history_reader.invalidate.assert_called_once()
        self.assertFalse(w._history_pending_auto); self.assertEqual(w._displayed_filters,f)

    def test_ui_request_enqueues_instead_of_querying_synchronously(self):
        from orbit.ui import main
        f=history.Filters(term='new')
        w=SimpleNamespace(_history_reader=Mock(),_render_key=None,_displayed_filters=None,tree=Mock(),
                          active_filters=Mock(return_value=f),current_page=0,history_loading=Mock(),history_read_failed=Mock())
        with patch.object(history,'query_page') as query:
            main.MainWindow.refresh_table(w)
            query.assert_not_called()
        w.history_loading.assert_called_once_with(clear=True)
        self.assertEqual(w._history_reader.request.call_args.args[0].filters,f)

    def test_auto_refresh_keeps_valid_snapshot_and_selection(self):
        from orbit.ui import main
        f=history.Filters(term='old'); db=Path('old.db')
        w=SimpleNamespace(_history_reader=Mock(),_render_key=(str(db),date.today(),0,()),_displayed_filters=f,tree=Mock(),
                          active_filters=Mock(return_value=f),current_page=0,history_loading=Mock(),history_read_failed=Mock())
        with patch.object(storage,'DB_PATH',db): main.MainWindow.refresh_table(w,keep=True)
        self.assertTrue(w._history_pending_auto); w.history_loading.assert_not_called()
        self.assertEqual(w._displayed_filters,f)

    def test_auto_error_keeps_previously_displayed_snapshot(self):
        from orbit.ui import main
        req=Request(Path('old.db'),history.Filters(),0,1,date(2026,1,1)); w=self.window(req)
        w._history_pending_auto=True; w.view_paused=False; w.status=Mock()
        w._history_reader.poll.return_value=Outcome(req,error=sqlite3.OperationalError('database locked'))
        with patch.object(storage,'DB_PATH',req.db),patch.object(main.QApplication,'activeModalWidget',return_value=None),patch.object(main.QApplication,'activePopupWidget',return_value=None):
            main.MainWindow.process_history_reader(w)
        w.history_read_failed.assert_not_called(); w.present_history.assert_not_called(); w.status.setText.assert_called_once()

    def test_user_stop_invalidates_automatic_chrome_read(self):
        from orbit.ui import main
        from orbit.collectors import details
        cfg=chrome_sync.Settings(chrome_sync.AUTOMATIC,'Default'); cache=details.ChromeCache()
        w=SimpleNamespace(_chrome_schedule=chrome_sync.Schedule(cfg),_chrome_cache=cache,
            live_timer=Mock(),_worker=SimpleNamespace(busy=True),_quitting=False,_pending_scan=None,
            _pending_user_stop=False,_pending_stop=False,status=Mock())
        main.MainWindow.stop_live(w,user=True)
        self.assertIsNot(w._chrome_cache,cache); self.assertTrue(w._pending_stop)

    def test_stale_chrome_result_after_stop_resume_not_committed(self):
        from orbit.ui import main
        from orbit.collectors import details, sources
        from orbit.core.worker import Result
        from orbit.core.privacy import Rules
        cfg=chrome_sync.Settings(chrome_sync.AUTOMATIC,'Default'); old=details.ChromeCache(); rules=Rules()
        db=Path('old.db'); reader=Mock(poll=Mock(return_value=Result('read',object())))
        w=SimpleNamespace(_chrome_reader=reader,_chrome_request=(cfg,db,rules,old,Mock(),Mock()),_chrome_prepared=None,
            _chrome_config_valid=True,_chrome_schedule=chrome_sync.Schedule(cfg),_chrome_cache=details.ChromeCache(),_collection_paused=False,_quitting=False,
            _session_ending=False,_pending_stop=False,collector=SimpleNamespace(enabled=True),submit_job=Mock(),update_chrome_status=Mock())
        with patch.object(storage,'DB_PATH',db),patch.object(sources,'EXCLUSIONS',rules):
            main.MainWindow.process_chrome_reader(w)
        w.submit_job.assert_not_called(); self.assertIsNone(w._chrome_request)
