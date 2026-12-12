import hashlib
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch, Mock
from types import SimpleNamespace
from orbit.core import chrome_sync as sync, storage
from orbit.collectors import details
from orbit.core.privacy import Rules
from orbit.core.db import connection

class ScheduleTests(unittest.TestCase):
    def test_manual_default_and_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(sync.load(tmp).mode, sync.MANUAL)
            cfg=sync.Settings(sync.AUTOMATIC,'Default',('example.test',))
            sync.save(tmp,cfg)
            self.assertEqual(sync.load(tmp),cfg)
            (Path(tmp)/'chrome_sync.json').write_text('{"mode":"automatic"}')
            with self.assertRaises(ValueError): sync.load(tmp)

    def test_modes_and_barriers(self):
        s=sync.Schedule(sync.Settings(sync.STARTUP,'Default'))
        self.assertFalse(s.due(0,live=False,busy=True))
        self.assertFalse(s.due(0,live=False,paused=True))
        self.assertTrue(s.due(0,live=False))
        s.accepted(0)
        self.assertFalse(s.due(600,live=True))
        s.reset(sync.Settings(sync.AUTOMATIC,'Default'))
        self.assertFalse(s.due(0,live=False))
        self.assertTrue(s.due(0,live=True))
        s.accepted(0)
        self.assertFalse(s.due(sync.INTERVAL-.01,live=True))
        self.assertFalse(s.due(sync.INTERVAL,live=True,closing=True))
        self.assertTrue(s.due(sync.INTERVAL,live=True))
        s.reset(sync.Settings())
        self.assertFalse(s.due(999,live=True))

    def test_domains_and_profiles(self):
        self.assertEqual(sync.normalize_domains(' EXAMPLE.test.\nexample.test\n'),('example.test',))
        self.assertTrue(sync.domain_excluded('a.example.test',('example.test',)))
        self.assertFalse(sync.domain_excluded('notexample.test',('example.test',)))
        for invalid in ('https://example.test','*.example.test','example.test/x'):
            with self.assertRaises(ValueError): sync.normalize_domains(invalid)
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,{'LOCALAPPDATA':tmp}):
            p=sync.chrome_root()/'Profile 2'/'History'
            self.assertEqual(sync.selected_profile(p),'Profile 2')
            with self.assertRaises(ValueError): sync.selected_profile(Path(tmp)/'Default'/'History')
            with self.assertRaises(ValueError): sync.Settings(sync.AUTOMATIC,'../Default')

class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.db=self.root/'activity.db'; self.source=self.root/'History'
        with patch.object(storage,'DB_PATH',self.db): storage.ensure_db()
        self.raw=details.EPOCH_US+1700000000*1000000
        with connection(self.source) as con:
            con.execute('CREATE TABLE urls(id INTEGER PRIMARY KEY,url TEXT)')
            con.execute('CREATE TABLE visits(id INTEGER PRIMARY KEY,url INTEGER,visit_time INTEGER,transition INTEGER)')
            con.executemany('INSERT INTO urls VALUES(?,?)',[(1,'https://example.test/a?token=secret'),(2,'https://private.test/path')])
            con.executemany('INSERT INTO visits VALUES(?,?,?,?)',[(1,1,self.raw,0),(2,2,self.raw,0)])

    def digest(self,p): return hashlib.sha256(p.read_bytes()).digest()
    def rows(self):
        with connection(self.db) as con: return con.execute('SELECT target_path FROM events ORDER BY id').fetchall()
    def imp(self,**kwargs): return details.chrome_sync_import(self.db,self.source,Rules(),now=1700000010,**kwargs)

    def test_snapshot_repeat_domain_and_manual_dedup(self):
        old=self.digest(self.source)
        self.assertEqual(self.imp(domains=('private.test',)).inserted,1)
        with connection(self.db) as con: seq=con.execute("SELECT seq FROM sqlite_sequence WHERE name='events'").fetchone()
        self.assertEqual(self.imp(domains=('private.test',)).inserted,0)
        with connection(self.db) as con: self.assertEqual(con.execute("SELECT seq FROM sqlite_sequence WHERE name='events'").fetchone(),seq)
        self.assertEqual(self.digest(self.source),old)
        self.assertEqual(self.rows(),[('https://example.test',)])
        self.assertEqual(details.chrome_import(self.db,self.source,Rules(),now=1700000010,domains=('private.test',)).inserted,0)

    def test_wal_open_and_source_not_modified(self):
        con=sqlite3.connect(self.source)
        try:
            con.execute('PRAGMA journal_mode=WAL'); con.execute('PRAGMA wal_autocheckpoint=0')
            con.execute('INSERT INTO visits VALUES(?,?,?,?)',(3,1,self.raw+1000000,0)); con.commit()
            wal=Path(str(self.source)+'-wal'); shm=Path(str(self.source)+'-shm')
            before={p:self.digest(p) for p in (self.source,wal,shm)}
            self.assertEqual(self.imp().inserted,3)
            self.assertEqual({p:self.digest(p) for p in before},before)
        finally: con.close()

    def test_dirty_rollback_journal_deferred(self):
        journal=Path(str(self.source)+'-journal'); journal.write_bytes(b'active transaction')
        with self.assertRaises(ValueError): self.imp()
        self.assertEqual(self.rows(),[])
        self.assertEqual(journal.read_bytes(),b'active transaction')

    def test_changed_source_deferred(self):
        digest=details._file_digest
        def changed(path,destination=None,**kw):
            if destination is None: return b'changed during read'
            return digest(path,destination,**kw)
        with patch.object(details,'_file_digest',side_effect=changed):
            with self.assertRaisesRegex(ValueError,'a changé'): self.imp()
        self.assertEqual(self.rows(),[])

    def test_new_visits_imported_and_old_source_deletion_not_mirrored(self):
        self.assertEqual(self.imp().inserted,2)
        with connection(self.source) as con:
            con.execute('DELETE FROM visits WHERE id=2')
            con.execute('INSERT INTO visits VALUES(?,?,?,?)',(3,1,self.raw+1000000,0))
        self.assertEqual(self.imp().inserted,1)
        self.assertEqual(len(self.rows()),3)
        self.assertEqual(self.imp().inserted,0)

    def test_insufficient_space_and_size_bound(self):
        with patch.object(details.shutil,'disk_usage',return_value=SimpleNamespace(free=0)):
            with self.assertRaisesRegex(ValueError,'Espace temporaire'): self.imp()
        with patch.object(details,'MAX_CHROME_BYTES',1):
            with self.assertRaisesRegex(ValueError,'volumineux'): self.imp()
        self.assertEqual(self.rows(),[])

    def test_excluded_profile_not_read(self):
        with patch.object(details,'_snapshot_chrome') as snap:
            with self.assertRaises(ValueError): details.chrome_sync_import(self.db,self.source,Rules.parse('app:chrome.exe'))
            snap.assert_not_called()

class UiTests(unittest.TestCase):
    def window(self, mode=sync.AUTOMATIC):
        return SimpleNamespace(_chrome_schedule=sync.Schedule(sync.Settings(mode,'Default')),
            _chrome_config_valid=True, _worker=SimpleNamespace(busy=False),
            _pending_stop=False, _pending_scan=None, _quitting=False, _session_ending=False,
            _collection_paused=False, collector=SimpleNamespace(enabled=True),
            update_chrome_status=Mock(), submit_job=Mock(return_value=True), refresh_automatic=Mock(),
            worker_idle=Mock(return_value=True), sync_live_status=Mock())

    def test_ui_timer_respects_pause_and_no_backlog(self):
        from tests import qt_stubs
        from orbit.ui import main, chrome_controller
        w=self.window()
        with patch.object(main.time,'monotonic',return_value=100):
            for field in ('_collection_paused','_pending_stop','_quitting','_session_ending'):
                setattr(w,field,True); main.MainWindow.maybe_sync_chrome(w); setattr(w,field,False)
            w._worker.busy=True; main.MainWindow.maybe_sync_chrome(w); w._worker.busy=False
            w.collector.enabled=False; main.MainWindow.maybe_sync_chrome(w); w.collector.enabled=True
            w.submit_job.assert_not_called()
            main.MainWindow.maybe_sync_chrome(w)
            main.MainWindow.maybe_sync_chrome(w)
        w.submit_job.assert_called_once()
        _,_,done,failed=w.submit_job.call_args.args
        with patch.object(main.time,'monotonic',return_value=100):
            failed(RuntimeError('private value'))
        self.assertNotIn('private value',w._chrome_last)
        self.assertTrue(w.collector.enabled)
        self.assertFalse(w._chrome_schedule.due(100+sync.FAILURE_INTERVAL-.01,live=True))
        self.assertTrue(w._chrome_schedule.due(100+sync.FAILURE_INTERVAL,live=True))
        with patch.object(main.time,'monotonic',return_value=180):
            done(details.ImportResult(1,1,0))
        self.assertFalse(w._chrome_schedule.due(180+sync.INTERVAL-.01,live=True))
        self.assertTrue(w._chrome_schedule.due(180+sync.INTERVAL,live=True))
        w.refresh_automatic.assert_called_once()

    def test_denied_automation_keeps_old_config(self):
        from tests import qt_stubs
        from orbit.ui import main, chrome_controller
        w=self.window(sync.MANUAL)
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,{'LOCALAPPDATA':tmp}):
            path=sync.chrome_root()/'Default'/'History'; path.parent.mkdir(parents=True); path.touch()
            input_dialog=SimpleNamespace(getItem=Mock(side_effect=[(sync.LABELS[sync.AUTOMATIC],True),(sync.PRECISION_LABELS[sync.DOMAIN],True)]),getMultiLineText=Mock(return_value=('',True)))
            picker=SimpleNamespace(getOpenFileName=Mock(return_value=(str(path),'')))
            message=SimpleNamespace(Yes=1,No=2,question=Mock(return_value=2))
            with patch.object(chrome_controller,'QInputDialog',input_dialog),patch.object(chrome_controller,'QFileDialog',picker),patch.object(chrome_controller,'QMessageBox',message),patch.object(sync,'save') as save:
                main.MainWindow.configure_chrome_sync(w)
            save.assert_not_called()
            self.assertEqual(w._chrome_schedule.config.mode,sync.MANUAL)
            w.submit_job.assert_not_called()

    def test_startup_busy_deferred_and_manual_no_job(self):
        from tests import qt_stubs
        from orbit.ui import main, chrome_controller
        w=self.window(sync.STARTUP); w.collector.enabled=False
        w.submit_job.return_value=False
        main.MainWindow.maybe_sync_chrome(w)
        self.assertFalse(w._chrome_schedule.startup_done)
        w.submit_job.return_value=True
        main.MainWindow.maybe_sync_chrome(w)
        self.assertTrue(w._chrome_schedule.startup_done)
        w._chrome_schedule.reset(sync.Settings()); w.submit_job.reset_mock()
        main.MainWindow.maybe_sync_chrome(w)
        w.submit_job.assert_not_called()

if __name__=='__main__': unittest.main()
