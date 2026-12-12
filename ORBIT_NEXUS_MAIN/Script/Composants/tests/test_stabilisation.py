"""Régressions audit Claude H1/H3 ; aucune vraie donnée utilisateur."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import sys
from tests.controller_fixture import live_window
from tests import qt_stubs
from tests.test_migration import make_v1_db
from orbit.core import storage
from orbit.core.db import connection
from orbit.collectors import sources, live
from orbit.ui import main

class StabilisationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/'activity.db'
        self.addCleanup(setattr, storage, 'DB_PATH', storage.DB_PATH)
        storage.DB_PATH = self.path

    def test_transient_window_race_returns_unknown(self):
        class WinError(Exception): pass
        gui = SimpleNamespace(GetForegroundWindow=lambda: 123, GetClassName=lambda _: "TestWindow")
        proc = SimpleNamespace(GetWindowThreadProcessId=Mock(side_effect=WinError('window gone')))
        with patch.object(live, 'os', SimpleNamespace(name='nt')), patch.dict(sys.modules, {'win32gui':gui,'win32process':proc,'pywintypes':SimpleNamespace(error=WinError)}):
            self.assertIsNone(live.foreground())

    def fake_window(self):
        return live_window()

    def test_single_failure_recovers_and_breaks_duration(self):
        w=self.fake_window()
        with patch.object(live,'foreground',side_effect=[OSError('transient'),None]):
            main.MainWindow.poll_live(w)
            w.live_timer.stop.assert_not_called()
            w.collector.usage.interrupt.assert_called_once()
            main.MainWindow.poll_live(w)
        self.assertEqual(w.collector.failures,0)
        self.assertFalse(w.collector.error)
        w.collector.session.poll.assert_called_once()

    def test_consecutive_failures_stop_after_five(self):
        w=self.fake_window()
        with patch.object(live,'foreground',side_effect=RuntimeError('test')):
            for i in range(4):
                main.MainWindow.poll_live(w)
                w.live_timer.stop.assert_not_called()
            main.MainWindow.poll_live(w)
        w.live_timer.stop.assert_called_once()
        self.assertFalse(w.collector.enabled)
        self.assertTrue(w.collector.error)

    def test_migration_saves_original_and_future_dates_survive(self):
        make_v1_db(self.path, [('old','C:/test.txt',123,sources.SRC_JUMPLIST)])
        storage.migrate_db()
        backups=list(self.path.parent.glob('activity.db.avant-migration-v1*.bak'))
        self.assertEqual(len(backups),1)
        with connection(backups[0]) as con:
            self.assertEqual(con.execute('SELECT event_time FROM events').fetchone()[0],123)
            self.assertEqual(con.execute('PRAGMA user_version').fetchone()[0],0)
        with connection(self.path) as con:
            self.assertEqual(con.execute('SELECT event_time FROM events').fetchone()[0],0)
            self.assertEqual(con.execute('PRAGMA user_version').fetchone()[0],1)
            con.execute('INSERT INTO events(shortcut_path,event_time,source) VALUES(?,?,?)',('future',456,sources.SRC_JUMPLIST))
        storage.migrate_db()
        with connection(self.path) as con:
            self.assertEqual(con.execute("SELECT event_time FROM events WHERE shortcut_path='future'").fetchone()[0],456)
        self.assertEqual(len(list(self.path.parent.glob('*.bak'))),1)

    def test_future_schema_refused_without_change(self):
        make_v1_db(self.path, [])
        with connection(self.path) as con: con.execute('PRAGMA user_version=999')
        before=self.path.read_bytes()
        with self.assertRaises(RuntimeError): storage.migrate_db()
        self.assertEqual(self.path.read_bytes(),before)

    def test_backup_failure_prevents_migration(self):
        make_v1_db(self.path,[('x','C:/test.txt',123,sources.SRC_JUMPLIST)])
        before=self.path.read_bytes()
        with patch.object(storage,'_backup_before_migration',side_effect=OSError('full disk'),create=True):
            with self.assertRaises(OSError): storage.migrate_db()
        self.assertEqual(self.path.read_bytes(),before)
