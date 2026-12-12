"""Regression tests: stalled COM, minimized Chrome batches and WAL copies."""
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
from orbit.core import com_lane, analytics, storage
from orbit.core.db import connection
from orbit.core.worker import SerialWorker
from orbit.collectors import details, sources, live
from tests import test_chrome_sync as fixtures
from tests.test_collect_live import shell_link


class LaneTests(unittest.TestCase):
    def test_timeout_does_not_queue_or_deliver_late_value(self):
        lane=com_lane.ReadLane(); release=threading.Event(); entered=threading.Event()
        def slow():
            entered.set(); release.wait(3); return 'old-private'
        try:
            self.assertEqual(lane.read(slow,.03).state,'timeout')
            self.assertTrue(entered.is_set())
            other=Mock(return_value='new')
            self.assertEqual(lane.read(other,.03).state,'busy')
            other.assert_not_called()
        finally:
            release.set()
        deadline=time.monotonic()+2
        while time.monotonic()<deadline:
            result=lane.read(lambda:'fresh',.1)
            if result.state=='ok': break
            time.sleep(.005)
        self.assertEqual(result,com_lane.ReadResult('ok','fresh'))

    def test_writer_can_finish_while_com_is_stuck(self):
        lane=com_lane.ReadLane(); gate=threading.Event(); worker=SerialWorker()
        try:
            def call(): return lane.read(lambda: gate.wait(3),.02)
            self.assertTrue(worker.submit('observe',call))
            deadline=time.monotonic()+2; result=None
            while result is None and time.monotonic()<deadline:
                result=worker.poll(); time.sleep(.005)
            self.assertEqual(result.value.state,'timeout')
            self.assertTrue(worker.submit('flush',lambda:42))
            result=None
            while result is None and time.monotonic()<deadline:
                result=worker.poll(); time.sleep(.005)
            self.assertEqual(result.value,42)
            self.assertTrue(worker.close())
        finally:
            gate.set()

    def test_error_and_nonstring_never_escape(self):
        lane=com_lane.ReadLane()
        def fail(): raise OSError('private')
        self.assertEqual(lane.read(fail,.5),com_lane.ReadResult('error'))
        self.assertEqual(lane.read(lambda:object(),.5),com_lane.ReadResult('error'))
        self.assertEqual(lane.read(lambda:'ok',.5),com_lane.ReadResult('ok','ok'))

    def test_no_wait_budget_never_starts_call(self):
        fn=Mock()
        self.assertEqual(com_lane.ReadLane().read(fn,0).state,'busy')
        fn.assert_not_called()

    def test_distinct_lanes_not_blocked_by_each_other(self):
        gate=threading.Event(); first=com_lane.ReadLane(); second=com_lane.ReadLane()
        try:
            self.assertEqual(first.read(lambda:gate.wait(2),.02).state,'timeout')
            self.assertEqual(second.read(lambda:'fresh',.5).value,'fresh')
        finally: gate.set()


class StorageAndSourceTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name); self.db=self.root/'activity.db'
        p=patch.object(storage,'DB_PATH',self.db); p.start(); self.addCleanup(p.stop)
        storage.ensure_db()

    def test_wal_probe_snapshot_backup_and_restore(self):
        from scripts.odk_probe import wal_probe
        # SQL is real; only the Windows eligibility decision is simulated.
        with patch.object(storage,'wal_eligible',return_value=True), patch.object(storage,'DATA_DIR',self.root):
            self.assertEqual(wal_probe(self.root),1)
        self.assertEqual(storage.DB_PATH,self.db)
        self.assertEqual(storage.backup_info(self.db)[0],1)
        with connection(self.db,readonly=True) as con:
            self.assertEqual(con.execute('PRAGMA journal_mode').fetchone()[0],'delete')

    def test_wal_probe_refuses_ineligible_storage(self):
        from scripts.odk_probe import wal_probe
        before=self.db.read_bytes()
        with patch.object(storage,'wal_eligible',return_value=False):
            self.assertEqual(wal_probe(self.root),0)
        self.assertEqual(self.db.read_bytes(),before)
        self.assertFalse((self.root/'wal-backup.db').exists())

    def test_analytics_missing_db_never_created(self):
        from datetime import date
        missing=self.root/'missing.db'; day=date.today()
        for query in (lambda: analytics.summary(missing,0,100),lambda:analytics.day_timeline(missing,day),
                      lambda:analytics.day_counts(missing,day,day),lambda:analytics.hour_counts(missing,day)):
            with self.assertRaises(Exception): query()
            self.assertFalse(missing.exists())

    def test_shortcut_timeout_binary_fallback_is_low_confidence(self):
        recent=self.root/'Recent'; recent.mkdir(); (recent/'a.lnk').write_bytes(shell_link(r'C:\Demo.txt'))
        with patch.object(sources,'recent_directory',return_value=recent),patch.object(sources,'HAS_WIN32COM',True),patch.object(com_lane,'resolve_shortcut',return_value=com_lane.ReadResult('timeout')):
            self.assertEqual(sources.scan_recent_lnk(self.db),1)
        with connection(self.db,readonly=True) as con:
            target,rel,note=con.execute('SELECT target_path,reliability,note FROM events').fetchone()
        self.assertEqual(target,r'C:\Demo.txt'); self.assertEqual(rel,sources.REL_LOW); self.assertIn('LinkInfo',note)
        self.assertEqual(sources.LAST_REPORTS[sources.SRC_RECENT_LNK].state,'Partiel')


class MinimizedChromeTests(unittest.TestCase):
    # Reuse setup helpers without inheriting/discovering the existing tests twice.
    setUp=fixtures.SnapshotTests.setUp
    rows=fixtures.SnapshotTests.rows
    def test_prepared_batch_has_no_raw_paths_or_tokens(self):
        prepared=details.prepare_chrome(self.db,self.source,sources.Rules())
        self.assertNotIn('secret',repr(prepared.batch)); self.assertNotIn('/path',repr(prepared.batch))
        self.assertEqual(prepared.batch.found,2)
        self.assertEqual(self.rows(),[])
        self.assertEqual(details.commit_chrome(self.db,prepared,now=1700000010).inserted,2)

    def test_commit_filters_current_domains_and_dates(self):
        prepared=details.prepare_chrome(self.db,self.source,sources.Rules())
        result=details.commit_chrome(self.db,prepared,now=1700000010,domains=('private.test',))
        self.assertEqual((result.found,result.inserted,result.ignored),(2,1,1))
        self.assertEqual(self.rows(),[('https://example.test',)])

    def test_changed_limit_rejected_before_write(self):
        prepared=details.prepare_chrome(self.db,self.source,sources.Rules(),limit=1)
        with self.assertRaises(ValueError): details.commit_chrome(self.db,prepared,limit=2)
        self.assertEqual(self.rows(),[])

    def test_clock_checked_at_commit_not_read(self):
        prepared=details.prepare_chrome(self.db,self.source,sources.Rules())
        result=details.commit_chrome(self.db,prepared,now=1600000000)
        self.assertEqual((result.inserted,result.ignored),(0,2))


class ProcessViewTests(unittest.TestCase):
    def setUp(self):
        from tests import qt_stubs
        from orbit.ui.process_view import ProcessViewMixin
        from types import SimpleNamespace
        self.view=ProcessViewMixin
        self.worker=SerialWorker()
        self.window=SimpleNamespace(_process_reader=self.worker,_process_request=None,
            _process_rows=[],_process_stamp=None,_quitting=False,_collection_paused=False,
            process_status=Mock(),process_tree=Mock(),render_processes=Mock())
        self.addCleanup(self.close_worker)

    def close_worker(self):
        deadline=time.monotonic()+2
        while self.worker.busy and time.monotonic()<deadline:
            self.worker.poll(); time.sleep(.005)
        self.worker.close()

    def wait(self):
        deadline=time.monotonic()+2
        while self.worker.busy and time.monotonic()<deadline:
            self.view.poll_process_snapshot(self.window); time.sleep(.005)
        self.assertFalse(self.worker.busy)

    def test_snapshot_uses_separate_read_lane(self):
        with patch.object(details,'process_snapshot',return_value=['synthetic']):
            self.view.refresh_processes(self.window)
            self.wait()
        self.assertEqual(self.window._process_rows,['synthetic'])
        self.window.render_processes.assert_called_once()

    def test_pause_then_resume_does_not_render_old_result(self):
        gate=threading.Event()
        try:
            with patch.object(details,'process_snapshot',side_effect=lambda _: (gate.wait(2),['stale'])[1]):
                self.view.refresh_processes(self.window)
                self.view.invalidate_process_snapshot(self.window)
                gate.set(); self.wait()
            self.assertEqual(self.window._process_rows,[])
            self.window.render_processes.assert_not_called()
        finally: gate.set()

    def test_changed_rules_drop_old_snapshot(self):
        with patch.object(details,'process_snapshot',return_value=['old']):
            self.view.refresh_processes(self.window)
            with patch.object(sources,'EXCLUSIONS',sources.Rules.parse('app:secret.exe')):
                self.wait()
        self.window.render_processes.assert_not_called()

    def test_no_request_during_pause(self):
        self.window._collection_paused=True
        with patch.object(details,'process_snapshot') as probe:
            self.view.refresh_processes(self.window)
        probe.assert_not_called(); self.assertFalse(self.worker.busy)


class SourceGuardTests(unittest.TestCase):
    def test_guard_does_not_follow_reparse_ancestor(self):
        from types import SimpleNamespace
        import stat
        with tempfile.TemporaryDirectory() as tmp:
            parent=Path(tmp)/'redirect'; child=parent/'secret.txt'
            original=Path.lstat
            touched=[]
            def fake(path):
                touched.append(path)
                if path==parent:
                    return SimpleNamespace(st_mode=stat.S_IFDIR,st_file_attributes=0x400)
                if path==child:
                    raise AssertionError('redirected child must not be inspected')
                return original(path)
            with patch.object(Path,'lstat',fake):
                self.assertFalse(sources.local_non_redirected_path(child))
            self.assertNotIn(child,touched)

    def test_guard_refuses_offline_metadata(self):
        from types import SimpleNamespace
        import stat
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'cloud.txt'; path.touch()
            original=Path.lstat
            for flag in (0x1000,0x40000,0x400000):
                with self.subTest(flag=flag), patch.object(Path,'lstat',lambda p: SimpleNamespace(st_mode=stat.S_IFREG,st_file_attributes=flag) if p==path else original(p)):
                    self.assertFalse(sources.local_non_redirected_path(path))

    def test_missing_target_only_permitted_for_metadata_probe(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'not-there'
            self.assertFalse(sources.local_non_redirected_path(path))
            self.assertTrue(sources.local_non_redirected_path(path,missing_ok=True))
            self.assertFalse(sources.local_non_redirected_path(Path(tmp)/'x'/'..'/'not-there',missing_ok=True))

    def test_registry_handles_closed_before_transaction(self):
        from types import SimpleNamespace
        import struct
        from contextlib import contextmanager
        active=[]
        class Key:
            def __enter__(self): active.append(self); return self
            def __exit__(self,*args): active.remove(self)
        def query(key,name):
            self.assertTrue(active)
            return (struct.pack('<ii',0,-1),0) if name=='MRUListEx' else ('synthetic.txt'.encode('utf-16-le')+b'\0\0',0)
        reg=SimpleNamespace(HKEY_CURRENT_USER=1,OpenKey=lambda *a:Key(),QueryInfoKey=lambda k:(0,1,0),QueryValueEx=query)
        @contextmanager
        def checked(db,**kwargs):
            self.assertEqual(active,[])
            with connection(db,**kwargs) as con: yield con
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/'activity.db'
            with patch.object(storage,'DB_PATH',db): storage.ensure_db()
            with patch.object(sources,'winreg',reg),patch.object(sources,'connection',checked):
                self.assertEqual(sources.scan_recentdocs_registry(db),1)
            with connection(db,readonly=True) as con:
                self.assertEqual(con.execute('SELECT display_name,event_time FROM events').fetchall(),[('synthetic.txt',0)])


class MissingStorageTests(unittest.TestCase):
    def test_existing_mode_never_creates_database(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/'missing.db'
            with self.assertRaises(sqlite3.OperationalError):
                with connection(db,existing=True): pass
            self.assertFalse(db.exists())

    def test_runtime_operations_do_not_recreate_missing_database(self):
        from orbit.core import history
        import sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/'missing.db'
            for write in (lambda:live.Session().observe(db,live.Observation(1,2,r'C:\demo.exe'),1),
                          lambda:analytics.record_interval(db,'s','demo.exe',1,2),
                          lambda:history.archive_recent(db,now=1),
                          lambda:storage.clear_activity(db,now=1)):
                with self.assertRaises(sqlite3.OperationalError): write()
                self.assertFalse(db.exists())

    def test_uri_metacharacters_work_with_existing_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/'hash # and percent %.db'
            with connection(db) as con: con.execute('CREATE TABLE test(n INTEGER)')
            with connection(db,existing=True) as con: con.execute('INSERT INTO test VALUES(1)')
            with connection(db,readonly=True) as con: self.assertEqual(con.execute('SELECT n FROM test').fetchone(),(1,))


class ExplorerGuardTests(unittest.TestCase):
    def fake_foreground(self, result, rules, exe=r'C:\Windows\explorer.exe', handles=(10,10)):
        import ctypes, os, sys
        from types import SimpleNamespace
        from contextlib import ExitStack
        kernel=Mock()
        kernel.OpenProcess.return_value=1
        def query(handle,flags,buf,size): buf.value=exe; return True
        kernel.QueryFullProcessImageNameW.side_effect=query
        def times(handle,creation,*_): creation._obj.dwLowDateTime=123; return True
        kernel.GetProcessTimes.side_effect=times
        gui=SimpleNamespace(GetForegroundWindow=Mock(side_effect=handles),GetClassName=lambda _: 'CabinetWClass')
        proc=SimpleNamespace(GetWindowThreadProcessId=lambda _: (1,os.getpid()+100))
        with ExitStack() as stack:
            stack.enter_context(patch.dict(sys.modules,{'win32gui':gui,'win32process':proc}))
            stack.enter_context(patch.object(ctypes,'WinDLL',return_value=kernel,create=True))
            stack.enter_context(patch.object(sources,'HAS_WIN32COM',True))
            stack.enter_context(patch.object(sources,'EXCLUSIONS',rules))
            resolver=stack.enter_context(patch.object(com_lane,'resolve_folder',return_value=result))
            observation=live._foreground_windows()
        return observation,resolver

    def test_unknown_folder_is_refused_when_folder_excluded(self):
        value,_=self.fake_foreground(com_lane.ReadResult('timeout'),sources.Rules.parse(r'dossier:C:\Private'))
        self.assertIsNone(value)

    def test_unknown_folder_without_exclusions_is_app_only(self):
        value,_=self.fake_foreground(com_lane.ReadResult('timeout'),sources.Rules())
        self.assertEqual(value.category,live.APP); self.assertEqual(value.folder,'')

    def test_late_window_change_rejected(self):
        value,_=self.fake_foreground(com_lane.ReadResult('ok',r'C:\Public'),sources.Rules(),handles=(10,11))
        self.assertIsNone(value)

    def test_other_app_does_not_invoke_com(self):
        value,resolver=self.fake_foreground(com_lane.ReadResult('ok',r'C:\Public'),sources.Rules(),exe=r'C:\Other.exe')
        self.assertEqual(value.category,live.APP); resolver.assert_not_called()
