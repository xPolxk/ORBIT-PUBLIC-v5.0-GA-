"""Real Python worker/SQLite, stubbed GUI. No personal data or native Windows API."""
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from tests import qt_stubs
from orbit.ui.main import MainWindow
from orbit.core import storage
from orbit.core.controller import Command
from orbit.core.db import connection
from orbit.core.worker import SerialWorker


class Bridge:
    submit_job=MainWindow.submit_job
    submit_maintenance=MainWindow.submit_maintenance
    worker_idle=MainWindow.worker_idle
    process_worker=MainWindow.process_worker
    apply_archive_change=MainWindow.apply_archive_change
    backup_history=MainWindow.backup_history
    choose_storage=MainWindow.choose_storage
    restore_history=MainWindow.restore_history
    confirm_restore=MainWindow.confirm_restore
    refresh_after_maintenance=MainWindow.refresh_after_maintenance
    archive_selected=MainWindow.archive_selected
    clear_history=MainWindow.clear_history
    database_info=MainWindow.database_info
    show_diagnostics=MainWindow.show_diagnostics
    redact_chrome=MainWindow.redact_chrome

    def __init__(self):
        self._worker=SerialWorker(logger=Mock())
        self._job_callback=self._job_error=None
        self._pending_stop=self._pending_user_stop=self._quitting=self._session_ending=False
        self._pending_scan=self._export_cancel=None
        self._modal_barrier=False
        self.collector=Mock(); self.status=Mock(); self.refresh_table=Mock()
        self.current_view='history'; self.analytics_pages={}
        self.setWindowTitle=Mock()
        self.stop_live=Mock()

    def drain(self):
        deadline=time.monotonic()+3
        while self._worker.busy and time.monotonic()<deadline:
            self.process_worker(); time.sleep(.005)
        if self._worker.busy:
            raise AssertionError('maintenance timeout')

    def close(self):
        self.drain(); assert self._worker.close()


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.w=Bridge(); self.addCleanup(self.w.close)

    def test_confirmed_maintenance_admits_under_barrier_and_timer_does_not(self):
        w=self.w; w._modal_barrier=True
        entered=threading.Event(); release=threading.Event(); self.addCleanup(release.set)
        owner=threading.get_ident(); result=[]
        def work():
            entered.set(); release.wait(2); return threading.get_ident()
        self.assertTrue(w.submit_maintenance('synthetic',work,lambda v:result.append((v,threading.get_ident())),Mock()))
        self.assertTrue(entered.wait(1)); self.assertFalse(w.submit_job('tick',Mock(),Mock()))
        self.assertFalse(w.submit_maintenance('second',Mock(),Mock(),Mock()))
        self.assertFalse(w._worker.close()); self.assertEqual(result,[])
        w.collector.handle.assert_called_once_with(Command.INTERRUPT)
        w._modal_barrier=False; release.set(); w.drain()
        self.assertEqual(len(result),1); self.assertNotEqual(result[0][0],owner); self.assertEqual(result[0][1],owner)

    def test_error_delivered_on_owner_and_worker_recovers(self):
        w=self.w; error=OSError('synthetic'); result=[]; complete=Mock()
        self.assertTrue(w.submit_maintenance('fail',Mock(side_effect=error),complete,lambda e:result.append((e,threading.get_ident()))))
        w.drain(); self.assertEqual(result,[(error,threading.get_ident())]); complete.assert_not_called()
        self.assertTrue(w.submit_maintenance('retry',lambda:4,complete,Mock())); w.drain(); complete.assert_called_once_with(4)

    def test_quit_waits_for_confirmed_work_and_suppresses_dialog(self):
        w=self.w; entered=threading.Event(); release=threading.Event(); self.addCleanup(release.set)
        complete=Mock(); failed=Mock()
        def work(): entered.set(); release.wait(2); return 42
        self.assertTrue(w.submit_maintenance('test',work,complete,failed)); self.assertTrue(entered.wait(1))
        w._quitting=True; w._pending_stop=True; w.process_worker(); w.stop_live.assert_not_called()
        release.set(); w.drain(); complete.assert_not_called(); failed.assert_not_called(); w.stop_live.assert_called_once_with(user=False)

    def test_missing_worker_and_session_end_are_refused(self):
        w=self.w; action=Mock(); w._session_ending=True
        self.assertFalse(w.submit_maintenance('test',action,Mock(),Mock())); action.assert_not_called()
        w._session_ending=False; worker=w._worker; w._worker=None
        try: self.assertFalse(w.submit_maintenance('test',action,Mock(),Mock()))
        finally: w._worker=worker
        action.assert_not_called()

    def test_archive_snapshot_and_refresh_only_after_commit(self):
        w=self.w
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/'activity.db'
            with patch.object(storage,'DB_PATH',db):
                storage.ensure_db()
                with connection(db) as con:
                    con.execute("INSERT INTO events(shortcut_path,event_time,source) VALUES('a',?,'synthetic')",(time.time(),))
                ids=[1]; w.archive_selected(ids); ids.clear()
                w.refresh_table.assert_not_called(); w.drain(); w.refresh_table.assert_called_once()
                with connection(db,readonly=True) as con:
                    self.assertEqual(con.execute('SELECT manual_archived FROM events').fetchall(),[(1,)])

    def test_clear_confirmation_and_database_operation_order(self):
        w=self.w; w._vlc_auto=True; w._steam_path='synthetic'; order=[]
        w.set_vlc_auto=lambda v:order.append(('vlc',v)); w.set_steam_auto=lambda v:order.append(('steam',v))
        from orbit.ui import main
        def clear(db): order.append(('clear',threading.get_ident()))
        with patch.multiple(main.QMessageBox,Yes=1,No=2,create=True),patch.object(main.QMessageBox,'question',return_value=2),patch.object(storage,'clear_activity',side_effect=clear) as erase:
            w.clear_history(); erase.assert_not_called(); self.assertEqual(order,[])
        with patch.multiple(main.QMessageBox,Yes=1,No=2,create=True),patch.object(main.QMessageBox,'question',return_value=1),patch.object(storage,'clear_activity',side_effect=clear):
            w.clear_history(); w.drain()
        self.assertEqual(order[:2],[('vlc',False),('steam',None)]); self.assertNotEqual(order[2][1],threading.get_ident())
        self.assertEqual([x.args[0] for x in w.collector.handle.call_args_list],[Command.INTERRUPT,Command.CLEAR_USAGE])
        w.refresh_table.assert_called_once()

    def test_clear_failed_disabling_does_not_erase(self):
        w=self.w; w._vlc_auto=True; w._steam_path=None
        w.set_vlc_auto=Mock(side_effect=OSError('synthetic'))
        from orbit.ui import main
        with patch.multiple(main.QMessageBox,Yes=1,No=2,create=True),patch.object(main.QMessageBox,'question',return_value=1),patch.object(storage,'clear_activity') as erase,patch.object(main.QMessageBox,'critical') as alert:
            w.clear_history(); erase.assert_not_called(); alert.assert_called_once()
        self.assertFalse(w._worker.busy)

    def test_database_info_io_worker_dialog_owner(self):
        from orbit.ui import main
        w=self.w; owner=threading.get_ident(); ids=[]; dialogs=[]
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/'activity.db'; db.touch()
            def info(path): ids.append(threading.get_ident()); self.assertEqual(path,db); return 1,2,1
            with patch.object(storage,'DB_PATH',db),patch.object(storage,'backup_info',side_effect=info),patch.object(main.QMessageBox,'information',side_effect=lambda *a:dialogs.append(threading.get_ident())):
                w.database_info(); self.assertEqual(dialogs,[]); w.drain()
        self.assertEqual(dialogs,[owner]); self.assertEqual(len(ids),1); self.assertNotEqual(ids[0],owner)

    def test_backup_flushes_before_copy_and_reports_on_owner(self):
        from orbit.ui import main
        w=self.w; owner=threading.get_ident(); calls=[]
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); db=root/'activity.db'; dest=root/'save.db'
            with patch.multiple(storage,DB_PATH=db,DATA_DIR=root,CONFIG_PATH=root/'settings.json'):
                storage.ensure_db()
                def flush():
                    calls.append(('flush',threading.get_ident()))
                    with connection(db) as con: con.execute("INSERT INTO events(shortcut_path,event_time,source) VALUES('sample',123,'synthetic')")
                w.collector.usage.flush=flush
                with patch.multiple(main.QMessageBox,Yes=1,No=2,create=True),patch.object(main.QMessageBox,'question',return_value=1),patch.object(main.QFileDialog,'getSaveFileName',return_value=(str(dest),'')),patch.object(main.QMessageBox,'information',side_effect=lambda *a:calls.append(('dialog',threading.get_ident()))):
                    w.backup_history(); w.drain()
                self.assertEqual(storage.backup_info(dest),(1,0,1))
        self.assertEqual([x[0] for x in calls],['flush','dialog']); self.assertNotEqual(calls[0][1],owner); self.assertEqual(calls[1][1],owner)

    def test_move_storage_finishes_schema_before_new_path_and_refresh(self):
        from orbit.ui import main
        w=self.w
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); db=root/'activity.db'; cfg=root/'settings.json'; folder=root/'new'
            with patch.multiple(storage,DB_PATH=db,DATA_DIR=root,CONFIG_PATH=cfg):
                storage.ensure_db(); before=db.read_bytes(); old_ensure=storage.ensure_db; checked=[]
                def ensure(path):
                    checked.append(storage.DB_PATH); self.assertFalse(cfg.exists()); old_ensure(path)
                with patch.object(main.QFileDialog,'getExistingDirectory',return_value=str(folder)),patch.object(main.QMessageBox,'information') as dialog,patch.object(storage,'ensure_db',side_effect=ensure):
                    w.choose_storage(); w.drain()
                self.assertEqual(checked,[db]); self.assertEqual(storage.DB_PATH,folder/'WindowsActivityExplorer'/'activity.db')
                self.assertEqual(db.read_bytes(),before); self.assertEqual(storage.backup_info(storage.DB_PATH),(0,0,1))
                w.refresh_table.assert_called_once(); dialog.assert_called_once(); w.collector.session_factory.assert_called_once()

    def test_restore_preview_then_confirm_no_write_when_declined(self):
        from orbit.ui import main
        w=self.w
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); db=root/'activity.db'; cfg=root/'settings.json'; source=root/'save.db'; folder=root/'new'
            with patch.multiple(storage,DB_PATH=db,DATA_DIR=root,CONFIG_PATH=cfg):
                storage.ensure_db(); storage.backup_to(source); before=db.read_bytes()
                with patch.object(main.QFileDialog,'getOpenFileName',return_value=(str(source),'')),patch.object(main.QFileDialog,'getExistingDirectory',return_value=str(folder)),patch.multiple(main.QMessageBox,Yes=1,No=2,create=True),patch.object(main.QMessageBox,'question',return_value=2) as question:
                    w.restore_history(); question.assert_not_called(); w.drain(); question.assert_called_once()
                self.assertEqual(storage.DB_PATH,db); self.assertEqual(db.read_bytes(),before); self.assertFalse(folder.exists()); w.refresh_table.assert_not_called()

    def test_restore_preview_then_commit_on_worker(self):
        from orbit.ui import main
        w=self.w
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); db=root/'activity.db'; cfg=root/'settings.json'; source=root/'save.db'; folder=root/'new'
            with patch.multiple(storage,DB_PATH=db,DATA_DIR=root,CONFIG_PATH=cfg):
                storage.ensure_db(); storage.backup_to(source)
                with connection(db) as con: con.execute("INSERT INTO events(shortcut_path,event_time,source) VALUES('sample',123,'synthetic')")
                before=db.read_bytes(); backup=source.read_bytes()
                with patch.object(main.QFileDialog,'getOpenFileName',return_value=(str(source),'')),patch.object(main.QFileDialog,'getExistingDirectory',return_value=str(folder)),patch.multiple(main.QMessageBox,Yes=1,No=2,create=True),patch.object(main.QMessageBox,'question',return_value=1),patch.object(main.QMessageBox,'information') as dialog:
                    w.restore_history(); w.drain(); dialog.assert_called_once()
                self.assertEqual(storage.DB_PATH,folder/'WindowsActivityExplorer'/'activity.db'); self.assertEqual(storage.backup_info(storage.DB_PATH),(0,0,1))
                self.assertEqual(db.read_bytes(),before); self.assertEqual(source.read_bytes(),backup); w.refresh_table.assert_called_once()


    def test_failed_clear_does_not_discard_pending_durations(self):
        from orbit.ui import main
        w=self.w; w._vlc_auto=False; w._steam_path=None
        with patch.multiple(main.QMessageBox,Yes=1,No=2,create=True),patch.object(main.QMessageBox,'question',return_value=1),patch.object(storage,'clear_activity',side_effect=sqlite3.OperationalError('synthetic')),patch.object(main.QMessageBox,'critical') as alert:
            w.clear_history(); w.drain(); alert.assert_called_once()
        w.collector.handle.assert_called_once_with(Command.INTERRUPT); w.refresh_table.assert_not_called()

    def test_confirmed_redaction_runs_and_preserves_dates(self):
        from orbit.ui import main
        from orbit.collectors.details import CHROME
        w=self.w
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); db=root/'activity.db'
            with patch.multiple(storage,DB_PATH=db,DATA_DIR=root,CONFIG_PATH=root/'settings.json'):
                storage.ensure_db()
                with connection(db) as con:
                    con.execute("INSERT INTO events(shortcut_path,event_time,source,target_path,display_name,manual_archived) VALUES(?,?,?,?,?,1)",('synthetic',123,CHROME,'https://example.test/secret','https://example.test/secret'))
                with patch.multiple(main.QMessageBox,Yes=1,No=2,create=True),patch.object(main.QMessageBox,'question',return_value=2):
                    w.redact_chrome(); self.assertFalse(w._worker.busy)
                with connection(db,readonly=True) as con:
                    self.assertEqual(con.execute('SELECT target_path FROM events').fetchone()[0],'https://example.test/secret')
                with patch.multiple(main.QMessageBox,Yes=1,No=2,create=True),patch.object(main.QMessageBox,'question',return_value=1):
                    w.redact_chrome(); w.drain()
                with connection(db,readonly=True) as con:
                    self.assertEqual(con.execute('SELECT target_path,event_time,manual_archived FROM events').fetchall(),[('https://example.test',123,1)])
                w.refresh_table.assert_called_once()



class CopyTests(unittest.TestCase):
    def test_stalled_busy_retries_are_bounded_on_real_sqlite(self):
        with tempfile.TemporaryDirectory() as tmp:
            src=Path(tmp)/'a.db'; dst=Path(tmp)/'b.db'
            with connection(src) as c: c.execute('CREATE TABLE sample(id)'); c.execute('INSERT INTO sample VALUES(42)')
            original=src.read_bytes()
            with connection(src,existing=True,timeout=.01) as lock, connection(src,readonly=True,timeout=.01) as reader, connection(dst,timeout=.01) as dest:
                lock.execute('BEGIN EXCLUSIVE')
                with self.assertRaises(TimeoutError): storage.copy_sqlite(reader,dest,stall_seconds=.05)
                lock.rollback()
            self.assertEqual(src.read_bytes(),original)
            with connection(src,readonly=True) as reader,connection(dst,existing=True) as dest: storage.copy_sqlite(reader,dest)
            with connection(dst,readonly=True) as dest: self.assertEqual(dest.execute('SELECT * FROM sample').fetchall(),[(42,)])

    def test_restart_without_new_low_watermark_is_stall(self):
        source=Mock(); dest=Mock()
        def backup(_dest,*,pages,progress,sleep):
            for remaining in (500,300,800,400,300): progress(sqlite3.SQLITE_OK,remaining,1000)
        source.backup.side_effect=backup
        with self.assertRaises(TimeoutError): storage.copy_sqlite(source,dest,stall_seconds=3,clock=iter([0,1,2,3,4,5]).__next__)

    def test_forward_progress_and_done_allow_large_copy(self):
        source=Mock(); dest=Mock()
        def backup(_dest,*,pages,progress,sleep):
            for remaining in (500,300,100): progress(sqlite3.SQLITE_OK,remaining,1000)
            progress(sqlite3.SQLITE_DONE,0,1000)
        source.backup.side_effect=backup
        storage.copy_sqlite(source,dest,stall_seconds=3,clock=iter([0,1,2,3,99]).__next__)

    def test_explicit_source_copy_is_not_redirected_by_global_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); db=root/'source.db'; dest=root/'copy.db'
            with patch.object(storage,'DB_PATH',db): storage.ensure_db()
            before=db.read_bytes()
            with patch.object(storage,'DB_PATH',root/'missing.db'):
                storage.backup_to(dest,source=db)
                self.assertEqual(storage.backup_info(dest),(0,0,1))
            self.assertEqual(db.read_bytes(),before)

    def test_stall_does_not_publish_or_switch_original(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); db=root/'activity.db'; cfg=root/'settings.json'
            with patch.multiple(storage,DB_PATH=db,DATA_DIR=root,CONFIG_PATH=cfg):
                storage.ensure_db(); before=db.read_bytes()
                with patch.object(storage,'copy_sqlite',side_effect=TimeoutError('synthetic')):
                    with self.assertRaises(TimeoutError): storage.save_storage_path(root/'new')
                    with self.assertRaisesRegex(RuntimeError,'incomplète'): storage.backup_to(root/'bad.db')
                self.assertEqual(db.read_bytes(),before); self.assertEqual(storage.DB_PATH,db); self.assertFalse(cfg.exists())

    def test_restore_migration_failure_never_changes_active_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); db=root/'activity.db'; cfg=root/'settings.json'; source=root/'save.db'
            with patch.multiple(storage,DB_PATH=db,DATA_DIR=root,CONFIG_PATH=cfg):
                storage.ensure_db(); storage.backup_to(source); before=db.read_bytes(); backup=source.read_bytes(); seen=[]
                def fail(path): seen.append(storage.DB_PATH); raise RuntimeError('synthetic schema failure')
                with patch.object(storage,'ensure_db',side_effect=fail):
                    with self.assertRaises(RuntimeError): storage.restore_backup(source,root/'new')
                self.assertEqual(seen,[db]); self.assertEqual(storage.DB_PATH,db); self.assertFalse(cfg.exists())
                self.assertEqual(db.read_bytes(),before); self.assertEqual(source.read_bytes(),backup)

    def test_migration_of_missing_explicit_copy_cannot_recreate_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); missing=root/'missing.db'
            with patch.object(storage,'DATA_DIR',root):
                with self.assertRaises(sqlite3.OperationalError): storage.ensure_db(missing)
            self.assertFalse(missing.exists())

    def test_real_multipage_copy_in_wal_with_source_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); src=root/'source.db'; dest=root/'dest.db'
            writer=sqlite3.connect(src)
            try:
                self.assertEqual(writer.execute('PRAGMA journal_mode=WAL').fetchone()[0],'wal')
                writer.execute('CREATE TABLE sample(id INTEGER PRIMARY KEY, payload TEXT)')
                writer.executemany('INSERT INTO sample VALUES(?,?)',((n,str(n)+'x'*2048) for n in range(5000)))
                writer.commit()
                self.assertGreater(writer.execute('PRAGMA page_count').fetchone()[0],256)
                expected=writer.execute('SELECT * FROM sample ORDER BY id').fetchall()
                before=src.read_bytes(); wal=src.with_name(src.name+'-wal'); before_wal=wal.read_bytes()
                steps=[]
                with connection(src,readonly=True) as reader,connection(dest) as target:
                    class Probe:
                        def backup(self,destination,*,pages,progress,sleep):
                            def monitor(status,remaining,total):
                                steps.append((status,remaining,total)); progress(status,remaining,total)
                            reader.backup(destination,pages=pages,progress=monitor,sleep=sleep)
                    storage.copy_sqlite(Probe(),target)
                self.assertGreater(len(steps),1); self.assertEqual(steps[-1][0],sqlite3.SQLITE_DONE)
                self.assertEqual(src.read_bytes(),before); self.assertEqual(wal.read_bytes(),before_wal)
                with connection(dest,readonly=True) as target:
                    self.assertEqual(target.execute('SELECT * FROM sample ORDER BY id').fetchall(),expected)
                    self.assertEqual(target.execute('PRAGMA quick_check').fetchall(),[('ok',)])
            finally: writer.close()
