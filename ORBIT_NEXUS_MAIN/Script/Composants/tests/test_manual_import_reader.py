"""Voluntary imports: real worker, local synthetic data, invalidation and isolation."""
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from types import SimpleNamespace
from tests import qt_stubs
from tests.test_maintenance import Bridge
from tests import test_workspace
from orbit.core.manual_reader import ManualReader, Task
from orbit.core.reference_sync import ReferenceGroup
from orbit.core import storage
from orbit.core.db import connection
from orbit.core.privacy import Rules
from orbit.collectors import sources, details
from orbit.ui import main, workspace, inspection_controller


class ManualBridge(Bridge):
    poll_manual_import=main.MainWindow.poll_manual_import
    import_details=main.MainWindow.import_details
    def __init__(self):
        super().__init__(); self._manual_reader=ManualReader(); self._collection_paused=False
    def close(self):
        super().close()
        end=time.monotonic()+2
        while self._manual_reader.busy and time.monotonic()<end:
            self._manual_reader.poll(lambda _:False,Mock()); time.sleep(.005)
        assert self._manual_reader.close()


class ManualTests(unittest.TestCase):
    def setUp(self):
        self.w=ManualBridge(); self.addCleanup(self.w.close)
        self.reader=self.w._manual_reader
        self.commit=Mock(return_value='written'); self.done=Mock(); self.failed=Mock()
    def task(self,read):
        return Task(storage.DB_PATH,sources.EXCLUSIONS,read,self.commit,self.done,self.failed)
    def wait(self):
        end=time.monotonic()+2
        while (self.reader.busy or self.w._worker.busy) and time.monotonic()<end:
            self.w.process_worker(); time.sleep(.005)
        self.assertFalse(self.reader.busy); self.assertFalse(self.w._worker.busy)

    def test_stalled_read_keeps_writer_available_and_owner_callbacks(self):
        entered=threading.Event(); release=threading.Event(); self.addCleanup(release.set)
        owner=threading.get_ident(); threads=[]
        def read(): entered.set(); release.wait(2); return 'batch'
        self.commit.side_effect=lambda batch: (batch,threading.get_ident())
        self.done.side_effect=lambda value: threads.append((value,threading.get_ident()))
        self.assertTrue(self.reader.submit(self.task(read))); self.assertTrue(entered.wait(1))
        self.assertFalse(self.reader.submit(self.task(Mock())))
        self.assertTrue(self.w.submit_job('journal',lambda:42,Mock())); self.w.drain()
        self.commit.assert_not_called(); self.assertTrue(self.reader.busy)
        release.set(); self.wait(); self.commit.assert_called_once_with('batch')
        self.assertEqual(len(threads),1); self.assertEqual(threads[0][1],owner); self.assertNotEqual(threads[0][0][1],owner)

    def test_invalidate_while_reading_then_resume_never_commits(self):
        release=threading.Event(); self.addCleanup(release.set)
        self.reader.submit(self.task(lambda:release.wait(2)))
        self.reader.invalidate(); release.set(); self.wait(); self.commit.assert_not_called(); self.done.assert_not_called()

    def test_changed_database_rejects_batch(self):
        self.reader.submit(self.task(lambda:'batch'))
        with patch.object(storage,'DB_PATH',Path('another.db')): self.wait()
        self.commit.assert_not_called()

    def test_changed_rules_rejects_batch(self):
        self.reader.submit(self.task(lambda:'batch'))
        with patch.object(sources,'EXCLUSIONS',Rules.parse('app:secret.exe')): self.wait()
        self.commit.assert_not_called()

    def test_pause_rejects_batch(self):
        self.reader.submit(self.task(lambda:'batch')); self.w._collection_paused=True
        self.wait(); self.commit.assert_not_called()

    def test_ready_batch_retries_writer_rejection_then_invalidates(self):
        self.reader.submit(self.task(lambda:'batch')); admit=Mock(return_value=False)
        end=time.monotonic()+2
        while self.reader.result is None and time.monotonic()<end:
            self.reader.poll(lambda _:True,admit); time.sleep(.005)
        self.assertIsNotNone(self.reader.result); self.assertTrue(self.reader.busy)
        self.reader.invalidate(); self.assertFalse(self.reader.busy)
        self.commit.assert_not_called(); self.done.assert_not_called()

    def test_private_error_masked_and_reader_reusable(self):
        self.reader.submit(self.task(Mock(side_effect=OSError('PRIVATE-PATH')))); self.wait()
        self.failed.assert_called_once(); self.assertNotIn('PRIVATE-PATH',str(self.failed.call_args))
        self.commit.assert_not_called()
        self.reader.submit(self.task(lambda:'batch')); self.wait(); self.commit.assert_called_once()

    def test_user_consent_to_steam_selects_separate_read(self):
        w=self.w; w._hidden_tabs={'games'}
        with patch.object(inspection_controller,'QMessageBox',SimpleNamespace(Yes=1,No=2,question=Mock(return_value=1),information=Mock(),warning=Mock())),patch.object(inspection_controller,'QFileDialog',SimpleNamespace(getExistingDirectory=Mock(return_value='steamapps'))),patch.object(details,'prepare_steam',return_value=details.ReferenceBatch((),0,0)) as read,patch.object(details,'commit_references',return_value=details.ImportResult(0,0,0)) as commit:
            w.import_details('games'); self.assertTrue(self.reader.busy); self.assertFalse(w._worker.busy)
            self.wait(); read.assert_called_once(); commit.assert_called_once()

    def test_chrome_prepare_only_and_commit_policy_applied_later(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); db=root/'activity.db'; path=root/'History'; stamp=1700000000
            with patch.object(storage,'DB_PATH',db): storage.ensure_db()
            with connection(path) as con:
                con.execute('CREATE TABLE urls(id INTEGER PRIMARY KEY,url TEXT)')
                con.execute('CREATE TABLE visits(id INTEGER PRIMARY KEY,url INTEGER,visit_time INTEGER,transition INTEGER)')
                con.execute('INSERT INTO urls VALUES(1,?)',('https://example.test/PRIVATE?token=SECRET',))
                con.execute('INSERT INTO visits VALUES(1,1,?,0)',(details.EPOCH_US+stamp*1000000,))
            original=db.read_bytes(); source=path.read_bytes()
            batch=details.prepare_manual_chrome(db,path,Rules())
            self.assertEqual(db.read_bytes(),original); self.assertEqual(path.read_bytes(),source)
            self.assertNotIn('PRIVATE',repr(batch)); self.assertNotIn('SECRET',repr(batch))
            # Current deletion policy is checked in the writer, not the reader.
            storage.forget_chrome_domain(db,'example.test',now=stamp+1)
            self.assertEqual(details.commit_manual_chrome(db,batch,now=stamp+2).inserted,0)
            self.assertEqual(path.read_bytes(),source)


class IndependentSourcesTests(unittest.TestCase):
    close_reader=test_workspace.VlcTests.close_reader
    def test_stalled_vlc_does_not_prevent_steam(self):
        w=test_workspace.VlcTests.fixture(self); group=ReferenceGroup(); w._reference_reader=group; w._steam_path=Path('steamapps'); w._vlc_next=0; w._steam_next=1
        release=threading.Event(); entered=threading.Event()
        def cleanup():
            release.set(); end=time.monotonic()+2
            while any(lane.worker.busy for lane in group.lanes.values()) and time.monotonic()<end:
                for lane in group.lanes.values(): lane.poll()
                time.sleep(.005)
            self.assertTrue(group.close())
        self.addCleanup(cleanup)
        def stuck(*_): entered.set(); release.wait(2); return details.ReferenceBatch((),0,0)
        with patch.object(workspace,'vlc_path',return_value=Path('vlc-qt-interface.ini')),patch.object(details,'prepare_vlc',side_effect=stuck),patch.object(details,'prepare_steam',return_value=details.ReferenceBatch((),0,0)) as steam:
            workspace.WorkspaceMixin.maybe_sync_vlc(w); self.assertTrue(entered.wait(1))
            end=time.monotonic()+1
            while not w.submit_job.called and time.monotonic()<end:
                workspace.WorkspaceMixin.maybe_sync_vlc(w); time.sleep(.005)
            steam.assert_called_once(); self.assertTrue(group.lanes['VLC'].worker.busy)
            self.assertEqual(w.submit_job.call_args.args[0],'synchronisation Steam')


class SlowReaderTests(unittest.TestCase):
    def test_manual_warning_once_without_second_thread(self):
        reader=ManualReader(); gate=threading.Event()
        task=Task('db',Rules(),lambda:gate.wait(2),Mock(),Mock(),Mock())
        try:
            reader.submit(task); thread=reader.worker._thread
            self.assertFalse(reader.slow_notice(now=reader.started+119))
            self.assertTrue(reader.slow_notice(now=reader.started+120))
            self.assertFalse(reader.slow_notice(now=reader.started+240))
            self.assertFalse(reader.submit(task)); self.assertIs(reader.worker._thread,thread)
            reader.invalidate(); self.assertFalse(reader.slow_notice(now=reader.started+300))
        finally:
            gate.set(); end=time.monotonic()+2
            while reader.busy and time.monotonic()<end:
                reader.poll(lambda _:True,Mock()); time.sleep(.005)
            self.assertTrue(reader.close())

    def test_reference_warning_once_and_invalidated_read_not_reported(self):
        group=ReferenceGroup(); lane=group.lanes['VLC']; gate=threading.Event()
        try:
            lane.submit('VLC','path','db',Rules(),lambda *_:gate.wait(2))
            self.assertFalse(lane.slow_notice(now=lane.started+119))
            self.assertTrue(lane.slow_notice(now=lane.started+120))
            self.assertFalse(lane.slow_notice(now=lane.started+240))
            group.invalidate(); self.assertFalse(lane.slow_notice(now=lane.started+300))
        finally:
            gate.set(); end=time.monotonic()+2
            while lane.worker.busy and time.monotonic()<end: lane.poll(); time.sleep(.005)
            self.assertTrue(group.close())

    def test_reference_thread_launch_failure_defers_without_blocking_other_source(self):
        from orbit.core import worker
        w=test_workspace.VlcTests.fixture(self)
        self.addCleanup(w._reference_reader.close)
        w._vlc_next=0; w._steam_next=1; w._steam_path=Path('steamapps')
        # Failure must not escape the GUI timer or repeatedly create threads.
        with patch.object(workspace,'vlc_path',return_value=Path('vlc-qt-interface.ini')),patch.object(worker.Thread,'start',side_effect=RuntimeError('synthetic')):
            workspace.WorkspaceMixin.maybe_sync_vlc(w)
        self.assertGreater(w._vlc_next,time.monotonic()+55); self.assertGreater(w._steam_next,time.monotonic()+55)
        self.assertIsNone(w._reference_reader.request); self.assertFalse(w._reference_reader.worker.busy)

    close_reader=test_workspace.VlcTests.close_reader
