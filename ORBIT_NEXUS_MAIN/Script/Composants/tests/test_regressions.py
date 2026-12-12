"""Régressions v2.2 : aucune donnée réelle utilisée, pas de gc.collect()."""
import json
import sqlite3
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from orbit.core import storage as app
from orbit.collectors import sources
from orbit.core.db import connection

class RegressionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for key, value in {'DATA_DIR': self.root / 'data', 'DB_PATH': self.root / 'data' / 'activity.db', 'CONFIG_PATH': self.root / 'data' / 'settings.json'}.items():
            self.addCleanup(setattr, app, key, getattr(app, key))
            setattr(app, key, value)
        app.ensure_db()

    def insert(self, key, stamp, source, name='test.txt'):
        with connection(app.DB_PATH) as con:
            con.execute('INSERT INTO events(shortcut_path,event_time,source,display_name) VALUES(?,?,?,?)', (key, stamp, source, name))

    def test_connection_closes_even_if_reference_retained(self):
        with connection(app.DB_PATH) as con:
            con.execute('SELECT 1')
        with self.assertRaises(sqlite3.ProgrammingError):
            con.execute('SELECT 1')
        renamed = app.DB_PATH.with_suffix('.renamed')
        app.DB_PATH.rename(renamed)
        renamed.unlink()

    def test_rollback_and_close(self):
        with self.assertRaises(RuntimeError):
            with connection(app.DB_PATH) as con:
                con.execute("INSERT INTO events(shortcut_path,event_time,source) VALUES('x',1,'x')")
                raise RuntimeError('test')
        with self.assertRaises(sqlite3.ProgrammingError):
            con.execute('SELECT 1')
        with connection(app.DB_PATH) as check:
            self.assertEqual(check.execute('SELECT COUNT(*) FROM events').fetchone()[0],0)

    def test_legacy_same_key_multiple_dates_preserved(self):
        with connection(app.DB_PATH) as con:
            con.execute("PRAGMA user_version=0")
        for source in (sources.SRC_JUMPLIST, sources.SRC_RECENTDOCS):
            for stamp in (0, 100, 200):
                self.insert('old', stamp, source)
        app.migrate_db()
        app.migrate_db()
        with connection(app.DB_PATH) as con:
            rows=con.execute('SELECT event_time, note FROM events').fetchall()
        self.assertEqual(len(rows),6)
        self.assertTrue(all(r[0]==0 for r in rows))
        self.assertEqual(sum('Valeur brute' in (r[1] or '') for r in rows),4)

    def test_storage_copy_and_config(self):
        self.insert('original',100,sources.SRC_RECENT_LNK)
        old=app.DB_PATH
        app.save_storage_path(self.root / 'new')
        self.assertTrue(old.exists())
        self.assertEqual(json.loads(app.CONFIG_PATH.read_text())['db_path'],str(app.DB_PATH))
        for path in (old,app.DB_PATH):
            with connection(path) as con:
                self.assertEqual(con.execute('SELECT COUNT(*) FROM events').fetchone()[0],1)

    def test_storage_refuses_overwrite(self):
        target=self.root / 'new' / 'WindowsActivityExplorer' / 'activity.db'
        target.parent.mkdir(parents=True)
        target.write_bytes(b'original')
        old=app.DB_PATH
        with self.assertRaises(FileExistsError): app.save_storage_path(self.root / 'new')
        self.assertEqual(app.DB_PATH,old)
        self.assertEqual(target.read_bytes(),b'original')

    def test_missing_custom_db_not_silently_recreated(self):
        missing=self.root / 'missing' / 'activity.db'
        app.CONFIG_PATH.write_text(json.dumps({'db_path':str(missing)}))
        with self.assertRaises(FileNotFoundError): app.load_storage_path()
        self.assertFalse(missing.exists())

    def test_corrupt_db_not_erased(self):
        app.DB_PATH.write_bytes(b'corrupt database')
        with self.assertRaises(sqlite3.DatabaseError): app.ensure_db()
        self.assertEqual(app.DB_PATH.read_bytes(), b'corrupt database')

    def test_scan_exception_logged(self):
        def failing(*args): raise RuntimeError('test')
        with patch.object(sources.logger,'exception') as log:
            from tests import qt_stubs
            from orbit.ui import main as ui
            self.assertEqual(ui._safe_scan(failing,app.DB_PATH),0)
            log.assert_called_once()

    def test_recentdocs_no_fake_timestamp_or_mru_duplicates(self):
        class Key:
            def __enter__(self): return self
            def __exit__(self,*args): pass
        class Registry:
            HKEY_CURRENT_USER=1
            name='rapport.docx'
            index=1
            def OpenKey(self,*args): return Key()
            def QueryInfoKey(self,key): return (0,1,123456789)
            def QueryValueEx(self,key,name):
                if name=='MRUListEx': return (struct.pack('<ii',self.index,-1),0)
                return (self.name.encode('utf-16-le')+b'\0\0',0)
        reg=Registry()
        with patch.object(sources,'winreg',reg):
            self.assertEqual(sources.scan_recentdocs_registry(app.DB_PATH),1)
            reg.index=2
            self.assertEqual(sources.scan_recentdocs_registry(app.DB_PATH),0)
            reg.name='autre.docx'
            self.assertEqual(sources.scan_recentdocs_registry(app.DB_PATH),1)
        with connection(app.DB_PATH) as con:
            self.assertEqual(con.execute('SELECT event_time FROM events').fetchall(),[(0,),(0,)])

if __name__=='__main__': unittest.main()
