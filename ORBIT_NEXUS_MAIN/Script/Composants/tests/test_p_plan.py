"""Audit P1/P3 regression cases, no real profiles."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
from types import SimpleNamespace
from orbit.collectors import details
from orbit.core import storage, chrome_sync as sync
from orbit.core.db import connection
from orbit.core.privacy import Rules

class PlanTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name); self.db=self.root/'activity.db'; self.source=self.root/'History'
        with patch.object(storage,'DB_PATH',self.db): storage.ensure_db()
        self.stamp=1700000000
        with connection(self.source) as c:
            c.execute('CREATE TABLE urls(id INTEGER PRIMARY KEY,url TEXT)')
            c.execute('CREATE TABLE visits(id INTEGER PRIMARY KEY,url INTEGER,visit_time INTEGER,transition INTEGER)')
            c.execute('INSERT INTO urls VALUES(1,?)',('https://example.test/reset/VERY_SECRET?q=token#fragment',))
            c.execute('INSERT INTO visits VALUES(1,1,?,0)',(details.EPOCH_US+self.stamp*1000000,))
    def imp(self,**kwargs):
        return details.chrome_sync_import(self.db,self.source,Rules(),now=self.stamp+10,**kwargs)
    def test_safe_url_golden(self):
        for raw in ('https://example.test/reset/SECRET','https://example.test/a%2Fb?secret=1#frag','https://example.test:8443/path'):
            self.assertEqual(details.safe_url(raw),'https://example.test')
        self.assertIsNone(details.safe_url('https://user:pw@example.test/a'))
    def test_import_never_stores_path_in_display_or_target(self):
        self.assertEqual(self.imp().inserted,1)
        with connection(self.db) as c:
            self.assertEqual(c.execute('SELECT display_name,target_path FROM events').fetchall(),[('example.test','https://example.test')])
    def test_clear_blocks_automatic_and_manual_reimport(self):
        self.assertEqual(self.imp().inserted,1)
        storage.clear_activity(self.db,now=self.stamp+1)
        self.assertEqual(self.imp().inserted,0)
        self.assertEqual(details.chrome_import(self.db,self.source,Rules(),now=self.stamp+10).inserted,0)
        with connection(self.source) as c:
            c.execute('INSERT INTO visits VALUES(2,1,?,0)',(details.EPOCH_US+(self.stamp+2)*1000000,))
        self.assertEqual(self.imp().inserted,1)
        with connection(self.db) as c:
            self.assertEqual(c.execute('SELECT event_time FROM events').fetchall(),[(self.stamp+2,)])
    def test_clear_preserves_cutoff_after_second_clear_and_clock_rollback(self):
        self.imp(); storage.clear_activity(self.db,now=self.stamp+1)
        storage.clear_activity(self.db,now=self.stamp-10)
        self.assertEqual(self.imp().inserted,0)
    def test_legacy_consent_disables_auto(self):
        (self.root/'chrome_sync.json').write_text(json.dumps({'mode':'automatic','profile':'Default','domains':['private.test']}))
        cfg=sync.load(self.root)
        self.assertEqual(cfg.mode,sync.MANUAL); self.assertEqual(cfg.domains,('private.test',))
    def test_unchanged_source_skips_snapshot_and_changed_imports(self):
        cache=details.ChromeCache()
        self.assertEqual(self.imp(cache=cache).inserted,1)
        with patch.object(details,'_snapshot_chrome',wraps=details._snapshot_chrome) as snap:
            self.assertEqual(self.imp(cache=cache).inserted,0); snap.assert_not_called()
            with connection(self.source) as c:
                c.execute('INSERT INTO visits VALUES(2,1,?,0)',(details.EPOCH_US+(self.stamp+2)*1000000,))
            self.assertEqual(self.imp(cache=cache).inserted,1); snap.assert_called_once()
    def test_startup_retries_with_backoff(self):
        s=sync.Schedule(sync.Settings(sync.STARTUP,'Default'))
        s.accepted(0); s.failed(1)
        self.assertFalse(s.due(60,live=False)); self.assertTrue(s.due(61,live=False))
        s.accepted(61); s.failed(62)
        self.assertFalse(s.due(361,live=False)); self.assertTrue(s.due(362,live=False))
        s.accepted(362); s.finished(363); self.assertFalse(s.due(10000,live=False))

class DialogBarrierTests(unittest.TestCase):
    def test_timer_cannot_submit_during_modal(self):
        from tests import qt_stubs
        from orbit.ui.main import MainWindow
        w=SimpleNamespace(_worker=Mock(),_modal_barrier=True)
        self.assertFalse(MainWindow.submit_job(w,'tick',Mock(),Mock()))
        w._worker.submit.assert_not_called()

class StoragePlanTests(unittest.TestCase):
    setUp=PlanTests.setUp
    imp=PlanTests.imp
    def test_domain_forget_and_redact_preserve_other_history(self):
        self.imp()
        with connection(self.db) as c:
            c.execute('UPDATE events SET target_path=?,display_name=?',('https://example.test/secret','https://example.test/secret'))
            c.execute('INSERT INTO events(shortcut_path,event_time,source,target_path,display_name) VALUES(?,?,?,?,?)',('other',self.stamp,'Other','local','local'))
        self.assertEqual(storage.redact_chrome_history(self.db),1)
        with connection(self.db) as c:
            self.assertEqual(c.execute('SELECT target_path,display_name FROM events ORDER BY id').fetchall(),[('https://example.test','example.test'),('local','local')])
        self.assertEqual(storage.forget_chrome_domain(self.db,'example.test',now=self.stamp+1),1)
        self.assertEqual(self.imp().inserted,0)
        with connection(self.source) as c:
            c.execute('INSERT INTO visits VALUES(2,1,?,0)',(details.EPOCH_US+(self.stamp+2)*1000000,))
        self.assertEqual(self.imp().inserted,1)
    def test_wal_opt_in_and_backup_standalone(self):
        with patch.object(storage,'wal_eligible',return_value=True):
            self.assertEqual(storage.configure_wal(self.db,True),'wal')
            writer=__import__('sqlite3').connect(self.db)
            try:
                writer.execute('INSERT INTO events(shortcut_path,event_time,source) VALUES(?,?,?)',('a',1,'x')); writer.commit()
                with patch.object(storage,'DB_PATH',self.db): storage.backup_to(self.root/'backup.db')
                with connection(self.root/'backup.db') as c:
                    self.assertEqual(c.execute('SELECT count(*) FROM events').fetchone()[0],1)
                    self.assertEqual(c.execute('PRAGMA journal_mode').fetchone()[0],'delete')
            finally: writer.close()
            self.assertEqual(storage.configure_wal(self.db,False),'delete')
        with patch.object(storage,'wal_eligible',return_value=False):
            with self.assertRaises(ValueError): storage.configure_wal(self.db,True)

class ReadLaneTests(unittest.TestCase):
    setUp=PlanTests.setUp
    def test_read_only_preparation_does_not_insert_and_writer_runs_while_reader_busy(self):
        from orbit.core.worker import SerialWorker
        from tests.test_worker import wait
        import threading
        gate=threading.Event(); started=threading.Event()
        reader=SerialWorker(); writer=SerialWorker()
        def prepare():
            started.set(); gate.wait(2)
            return details.prepare_chrome(self.db,self.source,Rules())
        try:
            self.assertTrue(reader.submit('read',prepare)); self.assertTrue(started.wait(1))
            self.assertTrue(writer.submit('tick',lambda:42)); self.assertEqual(wait(writer).value,42)
            gate.set(); result=wait(reader); self.assertIsNone(result.error)
            with connection(self.db) as c: self.assertEqual(c.execute('SELECT count(*) FROM events').fetchone()[0],0)
            self.assertTrue(writer.submit('write',lambda:details.commit_chrome(self.db,result.value,now=self.stamp+10)))
            self.assertEqual(wait(writer).value.inserted,1)
        finally:
            gate.set()
            if reader.busy: wait(reader)
            if writer.busy: wait(writer)
            reader.close(); writer.close()
    def test_stale_read_is_not_written_after_rules_change(self):
        from tests import qt_stubs
        from orbit.ui import main
        from orbit.core.worker import Result
        from orbit.collectors import sources
        cfg=sync.Settings(sync.AUTOMATIC,'Default')
        reader=Mock(); reader.poll.return_value=Result('read',object())
        cache=details.ChromeCache()
        w=SimpleNamespace(_chrome_reader=reader,_chrome_request=(cfg,self.db,Rules(),cache,Mock(),Mock()),_chrome_prepared=None,
            _chrome_config_valid=True,_chrome_schedule=sync.Schedule(cfg),_chrome_cache=cache,_collection_paused=False,_quitting=False,
            _session_ending=False,_pending_stop=False,collector=SimpleNamespace(enabled=True),submit_job=Mock(),update_chrome_status=Mock())
        with patch.object(storage,'DB_PATH',self.db),patch.object(sources,'EXCLUSIONS',Rules.parse('app:chrome.exe')):
            main.MainWindow.process_chrome_reader(w)
        self.assertIsNone(w._chrome_request); w.submit_job.assert_not_called()

class ProcessPlanTests(unittest.TestCase):
    def test_api_classification_unknown_and_bounded(self):
        rows=[details.Process('lsass.exe',1,10,'Système essentiel présumé'),details.Process('x.exe',2,3,'Non déterminée'),details.Process('y.exe',3,2,'Non déterminée')]
        fn=Mock(side_effect=[True,False])
        result=details.classify_processes(rows,fn,limit=2)
        self.assertIn('Critique confirmé',result[0].importance)
        self.assertIn('pas un avis de sécurité',result[1].importance)
        self.assertEqual(result[2],rows[2]); self.assertEqual(fn.call_count,2)

class FurtherSafetyTests(unittest.TestCase):
    setUp=PlanTests.setUp
    imp=PlanTests.imp
    def test_short_alias_fail_closed_with_folder_rules(self):
        rules=Rules.parse(r'dossier:C:\Documents privés')
        self.assertTrue(rules.excludes(r'C:\DOCUME~1\test.txt'))
        self.assertFalse(Rules().excludes(r'C:\DOCUME~1\test.txt'))
    def test_policy_copied_with_backup_and_validation(self):
        from scripts import validate_copy
        self.imp(); storage.clear_activity(self.db,now=self.stamp+1)
        storage.forget_chrome_domain(self.db,'example.test',now=self.stamp+2)
        with patch.object(storage,'DB_PATH',self.db): storage.backup_to(self.root/'backup.db')
        original=validate_copy.snapshot(self.db); saved=validate_copy.snapshot(self.root/'backup.db')
        self.assertEqual(original['policy'],saved['policy']); self.assertEqual(len(saved['policy']),2)
        self.assertEqual(storage.chrome_domain_count(self.db,'example.test'),0)
        with self.assertRaises(ValueError): storage.forget_chrome_domain(self.db,'https://example.test')
    def test_wal_rejected_on_non_windows_or_missing_db(self):
        with patch.object(storage.os,'name','posix'):
            self.assertFalse(storage.wal_eligible(self.db))
        with self.assertRaises(FileNotFoundError): storage.configure_wal(self.root/'missing.db',False)
    def test_no_retries_after_four_startup_failures(self):
        s=sync.Schedule(sync.Settings(sync.STARTUP,'Default'))
        for i in range(4):
            s.accepted(i*1000); s.failed(i*1000+1)
        self.assertFalse(s.due(10000,live=False))
    def test_privacy_table_atomic_on_failed_delete(self):
        self.imp()
        with connection(self.db) as c:
            c.execute("CREATE TRIGGER test_fail BEFORE DELETE ON events BEGIN SELECT RAISE(ABORT,'test'); END")
        with self.assertRaises(__import__('sqlite3').DatabaseError): storage.clear_activity(self.db,now=self.stamp+1)
        with connection(self.db) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM events').fetchone()[0],1)
            self.assertIsNone(storage.chrome_ignore_before(c))

class CleanupTests(unittest.TestCase):
    setUp=PlanTests.setUp
    imp=PlanTests.imp
    def test_only_owned_marked_old_temp_is_deleted(self):
        import os,time
        good=self.root/(details.CHROME_TEMP_PREFIX+'abcdefgh'); good.mkdir()
        (good/details.CHROME_TEMP_MARKER).write_text(details.CHROME_TEMP_MAGIC,encoding='ascii')
        (good/'History').write_bytes(b'synthetic')
        other=self.root/'orbit-chrome-abcdefgh'; other.mkdir(); (other/'History').write_bytes(b'keep')
        unknown=self.root/(details.CHROME_TEMP_PREFIX+'ijklmnop'); unknown.mkdir(); (unknown/'History').write_bytes(b'keep')
        new=self.root/(details.CHROME_TEMP_PREFIX+'qrstuvwx'); new.mkdir(); (new/details.CHROME_TEMP_MARKER).write_text(details.CHROME_TEMP_MAGIC)
        now=time.time()
        for p in (good,other,unknown): os.utime(p,(now-7200,now-7200))
        candidates=details.owned_temp_orphans(now=now,root=self.root)
        self.assertEqual(candidates,(good,)); self.assertEqual(details.cleanup_owned_temp(candidates,now=now,root=self.root),1)
        self.assertFalse(good.exists()); self.assertTrue(other.exists()); self.assertTrue(unknown.exists()); self.assertTrue(new.exists())
    def test_forget_all_chrome_does_not_remove_other_sources(self):
        self.imp()
        with connection(self.db) as c: c.execute('INSERT INTO events(shortcut_path,event_time,source) VALUES(?,?,?)',('keep',self.stamp,'Other'))
        self.assertEqual(storage.forget_all_chrome(self.db,now=self.stamp+1),1)
        self.assertEqual(self.imp().inserted,0)
        with connection(self.db) as c: self.assertEqual(c.execute('SELECT source FROM events').fetchall(),[('Other',)])
