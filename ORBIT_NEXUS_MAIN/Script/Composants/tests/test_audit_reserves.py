"""Réserves de l'audit Claude, sur bases synthétiques uniquement."""
import tempfile
import unittest
import sys
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from tests.controller_fixture import live_window
from tests import qt_stubs
from tests.test_migration import make_v1_db
from orbit.core import storage
from orbit.core.db import connection
from orbit.collectors import sources, live
from orbit.ui import main

class ReserveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'activity.db'
        self.addCleanup(setattr, storage, 'DB_PATH', storage.DB_PATH)
        storage.DB_PATH = self.path

    def backups(self):
        return list(self.path.parent.glob('activity.db.avant-migration-v1-*.bak'))

    def test_new_database_no_backup(self):
        storage.migrate_db()
        storage.migrate_db()
        self.assertEqual(self.backups(), [])
        with connection(self.path) as con:
            self.assertEqual(con.execute('PRAGMA user_version').fetchone()[0], 1)

    def test_legacy_manual_mark_preserved(self):
        storage.migrate_db()
        with connection(self.path) as con:
            con.execute('PRAGMA user_version=0')
            con.execute("INSERT INTO events(shortcut_path,event_time,source,manual_archived) VALUES('x',123,'test',1)")
        storage.migrate_db()
        with connection(self.path) as con:
            self.assertEqual(con.execute('SELECT manual_archived,event_time FROM events').fetchone(), (1,123))
        self.assertEqual(len(self.backups()),1)

    def test_failed_migration_backup_count_bounded(self):
        make_v1_db(self.path, [('x','C:/test.txt',123,'test')])
        for _ in range(3):
            with patch.object(storage, 'ensure_schema', side_effect=RuntimeError('migration échouée')):
                with self.assertRaises(RuntimeError): storage.migrate_db()
        self.assertLessEqual(len(self.backups()),2)
        self.assertGreaterEqual(len(self.backups()),1)
        with connection(self.path) as con:
            self.assertEqual(con.execute('PRAGMA user_version').fetchone()[0],0)
            self.assertEqual(con.execute('SELECT event_time FROM events').fetchone()[0],123)

    def test_low_disk_blocks_before_copy(self):
        make_v1_db(self.path, [('x','C:/test.txt',123,'test')])
        before=self.path.read_bytes()
        with patch('shutil.disk_usage', return_value=SimpleNamespace(free=0)):
            with self.assertRaisesRegex(RuntimeError,'espace'):
                storage.migrate_db()
        self.assertEqual(self.backups(),[])
        self.assertEqual(self.path.read_bytes(),before)

    def test_missing_usage_table_and_indexes_recreated(self):
        storage.migrate_db()
        with connection(self.path) as con:
            con.execute("INSERT INTO events(shortcut_path,event_time,source) VALUES('x',123,'test')")
            con.execute('DROP TABLE usage_spans')
            con.execute('DROP INDEX idx_events_time')
        storage.migrate_db()
        with connection(self.path) as con:
            self.assertEqual(con.execute('SELECT count(*) FROM usage_spans').fetchone()[0],0)
            self.assertEqual(con.execute('SELECT event_time FROM events').fetchone()[0],123)
            self.assertIsNotNone(con.execute("SELECT 1 FROM sqlite_master WHERE name='idx_events_time'").fetchone())

    def test_missing_events_fails_closed(self):
        storage.migrate_db()
        with connection(self.path) as con: con.execute('DROP TABLE events')
        with self.assertRaisesRegex(RuntimeError,'events'): storage.migrate_db()

    def test_import_error_not_hidden(self):
        with patch.object(live,'os',SimpleNamespace(name='nt')), patch.dict(sys.modules,{'pywintypes':None}):
            with self.assertRaises(ImportError): live.foreground()

    def test_normal_unknown_not_failure(self):
        w=self.fake_window()
        with patch.object(live,'foreground',return_value=None): main.MainWindow.poll_live(w)
        self.assertEqual(w.collector.failures,0)
        self.assertFalse(w.collector.error)
        self.assertIsNone(w.collector.unavailable_since)

    def fake_window(self):
        return live_window()

    def test_persistent_observation_error_visible_then_recovers(self):
        w=self.fake_window()
        def unavailable(*, on_unavailable=None):
            if on_unavailable: on_unavailable()
            return None
        with patch.object(live,'foreground',side_effect=unavailable), patch.object(main.time,'monotonic',side_effect=[100,161]):
            main.MainWindow.poll_live(w)
            main.MainWindow.poll_live(w)
        self.assertTrue(w.collector.unavailable)
        self.assertEqual(w.collector.failures,0)
        w.live_timer.stop.assert_not_called()
        with patch.object(live,'foreground',return_value=None): main.MainWindow.poll_live(w)
        self.assertFalse(w.collector.unavailable)
        self.assertIsNone(w.collector.unavailable_since)

    def test_win32_error_reports_unavailable(self):
        class WinError(Exception): pass
        report=Mock()
        with patch.object(live,'os',SimpleNamespace(name='nt')), patch.dict(sys.modules,{'pywintypes':SimpleNamespace(error=WinError)}), patch.object(live,'_foreground_windows',side_effect=WinError('gone')):
            self.assertIsNone(live.foreground(on_unavailable=report))
        report.assert_called_once()

    def test_duplicate_ignored_but_invalid_row_raises(self):
        storage.migrate_db()
        row=('x',None,'x',123,'test','low','test','')
        with connection(self.path) as con:
            self.assertEqual(con.execute(sources._INSERT_SQL,row).rowcount,1)
            self.assertEqual(con.execute(sources._INSERT_SQL,row).rowcount,0)
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute(sources._INSERT_SQL,(None,*row[1:]))
