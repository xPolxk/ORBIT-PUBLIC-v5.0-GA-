"""Régressions indépendantes issues de l'audit §18.4 (données synthétiques)."""
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from orbit.core.usage import Usage, IntervalBuffer
from orbit.core.worker import SerialWorker
from orbit.core.db import connection
from orbit.core.controller import Collector, Command
from orbit.collectors import details
from tests.test_worker import wait


class Audit292Tests(unittest.TestCase):
    def test_usage_rejects_wall_clock_jump(self):
        sink = Mock(); u = Usage(sink)
        obs = SimpleNamespace(executable='demo.exe')
        u.sample(obs, now=1, wall=100)
        u.sample(obs, now=2, wall=102)
        sink.assert_not_called()
        u.sample(obs, now=3, wall=103)
        self.assertEqual(sink.call_args.args[2:], (102,103))

    def test_buffer_failed_flag_retries_and_never_grows(self):
        writer=Mock(); b=IntervalBuffer(lambda:'same.db',writer,clock=lambda:0)
        b('s','a',1,2)
        writer.side_effect=OSError('locked')
        with self.assertRaises(OSError): b.flush()
        for i in range(3):
            with self.assertRaises(OSError): b('s','a',2+i,3+i)
        self.assertEqual(b.pending,[('s','a',1,2)])
        writer.side_effect=None
        b.flush_due()
        self.assertEqual(writer.call_args.args,('same.db',(('s','a',1,2),)))
        self.assertFalse(b.pending)

    def test_buffer_flushes_old_destination_before_switch(self):
        path=['old.db']; writer=Mock(); b=IntervalBuffer(lambda:path[0],writer,clock=lambda:0)
        b('s','a',1,2); path[0]='new.db'; b('s','a',2,3)
        writer.assert_called_once_with('old.db',(('s','a',1,2),))
        b.flush(); self.assertEqual(writer.call_args.args,('new.db',(('s','a',2,3),)))

    def test_controller_idle_filter_blocks_duration_not_event(self):
        obs=SimpleNamespace(executable='demo.exe'); session=Mock(); session.poll.return_value=1
        usage=Mock(); allowed=Mock(return_value=False)
        c=Collector(db_path=lambda:'test.db',foreground_fn=Mock(return_value=obs),session_factory=lambda:session,
                    usage=usage,scan_fn=Mock(),full_scan_fn=Mock(),clock=lambda:0,logger=Mock(),duration_allowed_fn=allowed)
        c.handle(Command.START); self.assertEqual(c.tick().added,1)
        session.poll.assert_called_once_with('test.db',obs); usage.sample.assert_called_once_with(None)
        allowed.return_value=True; c.tick(); self.assertEqual(usage.sample.call_args.args,(obs,))

    def test_worker_close_refuses_while_busy(self):
        entered=threading.Event(); release=threading.Event(); w=SerialWorker()
        def task():
            entered.set(); release.wait(2); return 42
        try:
            self.assertTrue(w.submit('work',task)); self.assertTrue(entered.wait(1))
            self.assertFalse(w.close(timeout=.01)); self.assertFalse(w.closed)
            release.set(); self.assertEqual(wait(w).value,42)
            self.assertTrue(w.submit('next',lambda:43)); self.assertEqual(wait(w).value,43)
        finally:
            release.set()
            if w.busy: wait(w)
            w.close()

    def test_chrome_snapshot_rejects_wal_growth_after_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'History'; dest=Path(tmp)/'copy'; dest.mkdir()
            with connection(p) as c:
                c.execute('CREATE TABLE urls(id INTEGER,url TEXT)'); c.execute('CREATE TABLE visits(id INTEGER,url INTEGER,visit_time INTEGER,transition INTEGER)')
            state=details._snapshot_state(p)
            with patch.object(details,'_snapshot_state',side_effect=[state,state,('changed',None)]):
                with self.assertRaisesRegex(ValueError,'a changé'): details._snapshot_chrome(p,dest,10)

    def test_import_refuses_reparse_point(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'History'; p.touch(); original=Path.lstat
            def fake(path):
                if path == p: return SimpleNamespace(st_mode=0o100644,st_file_attributes=0x400)
                return original(path)
            with patch.object(Path,'lstat',fake):
                with self.assertRaisesRegex(ValueError,'réanalyse'): details.checked_local(p)

    def test_readonly_connection_cannot_write(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'db.sqlite'
            with connection(p) as c: c.execute('CREATE TABLE t(x)')
            with connection(p,readonly=True) as c:
                with self.assertRaises(sqlite3.OperationalError): c.execute('INSERT INTO t VALUES(1)')
            with connection(p) as c: self.assertEqual(c.execute('SELECT count(*) FROM t').fetchone()[0],0)


class AdditionalCoreChecks(unittest.TestCase):
    def test_idle_preferences_validate_and_preserve_last_good_value(self):
        from orbit.core import storage
        with tempfile.TemporaryDirectory() as tmp, patch.object(storage,'DATA_DIR',Path(tmp)):
            self.assertEqual(storage.read_idle_minutes(),0)
            storage.save_idle_minutes(12)
            self.assertEqual(storage.read_idle_minutes(),12)
            for value in (True,-1,61,'12'):
                with self.assertRaises(ValueError): storage.save_idle_minutes(value)
                self.assertEqual(storage.read_idle_minutes(),12)
            (Path(tmp)/'idle_minutes.txt').write_text('61')
            with self.assertRaises(ValueError): storage.read_idle_minutes()

    def test_configured_storage_valid_or_explicitly_refused(self):
        import json
        from orbit.core import storage
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); old=root/'old'/'activity.db'; new=root/'activity.db'; new.touch()
            conf=root/'settings.json'
            with patch.object(storage,'DB_PATH',old), patch.object(storage,'CONFIG_PATH',conf):
                conf.write_text(json.dumps({'db_path':'relative/activity.db'}))
                with self.assertRaises(ValueError): storage.load_storage_path()
                self.assertEqual(storage.DB_PATH,old)
                conf.write_text(json.dumps({'db_path':str(root/'missing'/'activity.db')}))
                with self.assertRaises(FileNotFoundError): storage.load_storage_path()
                self.assertEqual(storage.DB_PATH,old)
                conf.write_text(json.dumps({'db_path':str(new)}))
                storage.load_storage_path(); self.assertEqual(storage.DB_PATH,new)

    def test_chrome_invalid_configuration_never_enables_automatic_import(self):
        from orbit.core import chrome_sync as sync
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'chrome_sync.json'
            for bad in ('x'*32001,'[]','{"mode":"automatic","profile":"Default","domains":["BAD.test"]}'):
                p.write_text(bad)
                with self.assertRaises(ValueError): sync.load(tmp)
            with self.assertRaises(ValueError): sync.Settings().path()
            for domains in ('example.test\n'+'a'*16001,'-bad.test','a..test'):
                with self.assertRaises(ValueError): sync.normalize_domains(domains)
            with patch.dict('os.environ',{'LOCALAPPDATA':''}):
                with self.assertRaises(ValueError): sync.chrome_root()
            self.assertTrue(sync.domain_excluded(None,()))

    def test_worker_finalize_error_logged_without_hang(self):
        log=Mock(); w=SerialWorker(finalize=Mock(side_effect=RuntimeError('test')),logger=log)
        self.assertTrue(w.close()); log.exception.assert_called_once()

    def test_storage_backup_refuses_invalid_paths(self):
        from orbit.core import storage
        with tempfile.TemporaryDirectory() as tmp, patch.object(storage,'DB_PATH',Path(tmp)/'missing.db'):
            with self.assertRaises(ValueError): storage.backup_to(Path(tmp)/'bad.txt')
            with self.assertRaises(FileNotFoundError): storage.backup_to(Path(tmp)/'new.db')
            self.assertFalse((Path(tmp)/'new.db').exists())

    def test_usage_pause_without_buffer_is_safe(self):
        u=Usage(); old=u.session; u.new_session(); self.assertNotEqual(u.session,old)
        u.flush(); u.flush_due(); u.clear(); self.assertIsNone(u.previous)

    def test_invalid_exclusion_rules_never_become_permissive(self):
        from orbit.core.privacy import Rules
        for text in ('app:', 'app:notes.txt', 'app:C:\\path\\demo.exe','unknown:demo.exe'):
            with self.assertRaises(ValueError): Rules.parse(text)
        self.assertFalse(Rules.parse('dossier:C:\\private').excludes('D:\\private\\doc.txt'))

    def test_empty_batch_never_opens_database(self):
        from orbit.core import analytics
        with patch.object(analytics,'connection') as con:
            analytics.record_intervals('missing.db',[])
            con.assert_not_called()
