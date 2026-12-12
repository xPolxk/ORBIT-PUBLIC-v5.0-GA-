"""Synthetic reference sources and real reader/writer hand-off."""
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from orbit.collectors import details, sources
from orbit.core import storage
from orbit.core.db import connection
from orbit.core.privacy import Rules
from orbit.core.reference_sync import ReferenceReader
from tests import qt_stubs
from orbit.ui import workspace as w
from tests.test_workspace import Config


class ReaderTests(unittest.TestCase):
    def setUp(self):
        self.reader=ReferenceReader()
        self.addCleanup(self.close_reader)
        self.rules=Rules()
    def close_reader(self):
        self.wait(); self.reader.close()
    def wait(self):
        deadline=time.monotonic()+2
        while self.reader.worker.busy and time.monotonic()<deadline:
            self.reader.poll(); time.sleep(.005)
        self.assertFalse(self.reader.worker.busy)
    def submit(self, read=lambda *_: 'batch'):
        return self.reader.submit('Steam','local','db',self.rules,read)
    def test_one_outstanding_and_writer_rejection(self):
        self.assertTrue(self.submit()); self.assertFalse(self.submit()); self.wait()
        admit=Mock(return_value=False); fail=Mock()
        self.reader.take(lambda _:True,admit,fail)
        self.assertIsNotNone(self.reader.ready); self.assertFalse(self.submit())
        admit.return_value=True; self.reader.take(lambda _:True,admit,fail)
        self.assertIsNone(self.reader.ready); fail.assert_not_called()
    def test_late_result_after_pause_resume(self):
        gate=threading.Event()
        self.addCleanup(gate.set)
        self.assertTrue(self.submit(lambda *_:gate.wait(1)))
        self.reader.invalidate(); gate.set(); self.wait()
        admit=Mock(); self.reader.take(lambda _:True,admit,Mock()); admit.assert_not_called()
    def test_ready_invalidated_before_write(self):
        self.submit(); self.wait(); self.reader.invalidate(); admit=Mock()
        self.reader.take(lambda _:True,admit,Mock()); admit.assert_not_called()
    def test_changed_rules_or_storage(self):
        self.submit(); self.wait(); admit=Mock()
        self.reader.take(lambda req:req.db=='new',admit,Mock()); admit.assert_not_called(); self.assertIsNone(self.reader.ready)
    def test_cache_only_success_and_invalidated(self):
        self.submit(); self.wait(); req,result=self.reader.ready
        self.assertFalse(self.reader.already_committed(req,result.value))
        self.reader.mark_committed(req,result.value); self.assertTrue(self.reader.already_committed(req,result.value))
        self.reader.invalidate(); self.reader.mark_committed(req,result.value)
        self.assertFalse(self.reader.already_committed(req,result.value))
    def test_read_error_no_private_payload(self):
        def fail(*_): raise OSError('private-file-name')
        self.submit(fail); self.wait(); req,result=self.reader.ready
        self.assertNotIn('private-file-name',str(result.error)); failed=Mock(); admit=Mock()
        self.reader.take(lambda _:True,admit,failed); failed.assert_called_once_with(req); admit.assert_not_called()


class ImportTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.root=Path(tmp.name)
        self.db=self.root/'activity.db'; self.folder=self.root/'steamapps'; self.folder.mkdir()
        with patch.object(storage,'DB_PATH',self.db): storage.ensure_db()
        self.manifest=self.folder/'appmanifest_42.acf'
    def manifest_at(self,stamp):
        self.manifest.write_text(f'"AppState" {{ "appid" "42" "name" "Synthetic" "LastPlayed" "{stamp}" }}')
    def count(self):
        with connection(self.db,readonly=True) as con: return con.execute('SELECT COUNT(*) FROM events').fetchone()[0]
    def test_steam_prepare_no_write_and_dedup(self):
        self.manifest_at(1700000000); before=self.db.read_bytes()
        batch=details.prepare_steam(self.folder,Rules(),now=1700000010)
        self.assertEqual(self.db.read_bytes(),before); self.assertEqual(batch.found,1)
        self.assertEqual(details.commit_references(self.db,batch).inserted,1)
        self.assertEqual(details.commit_references(self.db,batch).inserted,0)
        self.manifest_at(1700000001); self.assertEqual(details.commit_references(self.db,details.prepare_steam(self.folder,Rules(),now=1700000010)).inserted,1)
        self.assertEqual(self.count(),2)
    def test_steam_missing_or_excluded(self):
        with self.assertRaises(ValueError): details.prepare_steam(self.folder,Rules.parse('app:steam.exe'))
        with self.assertRaises(OSError): details.prepare_steam(self.root/'missing',Rules())
    def test_vlc_prepare_does_not_write(self):
        before=self.db.read_bytes(); batch=details.prepare_vlc_values(['C:/Films/a.mp4','C:/Films/a.mp4','https://example.test/'],Rules())
        self.assertEqual(before,self.db.read_bytes()); self.assertEqual(details.commit_references(self.db,batch).inserted,1)
        with connection(self.db,readonly=True) as con: self.assertEqual(con.execute('SELECT event_time FROM events').fetchone()[0],0)
    def test_missing_database_not_recreated(self):
        batch=details.prepare_vlc_values(['C:/Films/a.mp4'],Rules()); missing=self.root/'missing.db'
        with self.assertRaises(Exception): details.commit_references(missing,batch)
        self.assertFalse(missing.exists())
    def test_steam_consent_persisted_and_malformed_rejected(self):
        cfg=Config()
        for raw in ('',True,'accepted-v0:'+str(self.folder),'accepted-v1:relative/steamapps','accepted-v1:'+str(self.root)):
            cfg.values[w.STEAM_KEY]=raw; self.assertIsNone(w.steam_setting(cfg))
        w.persist(cfg,w.STEAM_KEY,'accepted-v1:'+str(self.folder)); self.assertEqual(w.steam_setting(cfg),self.folder)
        cfg.error=1; self.assertIsNone(w.steam_setting(cfg))
    def test_disable_steam_invalidates_pending(self):
        cfg=Config(); reader=Mock(); o=SimpleNamespace(_steam_path=self.folder,_reference_reader=reader,update_workspace_controls=Mock(),_steam_status=Mock())
        with patch.object(w.preferences,'settings',return_value=cfg): w.WorkspaceMixin.set_steam_auto(o,None)
        self.assertIsNone(o._steam_path); self.assertIsNone(w.steam_setting(cfg)); reader.invalidate.assert_called_once()

    def test_steam_scan_bytes_bounded_and_partial(self):
        self.manifest_at(1700000000)
        with patch.object(details,'MAX_MANIFEST_BYTES_TOTAL',1):
            batch=details.prepare_steam(self.folder,Rules(),now=1700000010)
        self.assertTrue(batch.limited); self.assertEqual(batch.rows,())
    def test_repeat_import_does_not_consume_autoincrement(self):
        self.manifest_at(1700000000); batch=details.prepare_steam(self.folder,Rules(),now=1700000010)
        details.commit_references(self.db,batch)
        with connection(self.db,readonly=True) as c: before=c.execute("SELECT seq FROM sqlite_sequence WHERE name='events'").fetchone()
        details.commit_references(self.db,batch)
        with connection(self.db,readonly=True) as c: self.assertEqual(c.execute("SELECT seq FROM sqlite_sequence WHERE name='events'").fetchone(),before)
