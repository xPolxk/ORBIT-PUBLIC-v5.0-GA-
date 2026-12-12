"""Failure injection: never switch the active history until the copy is published."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
from orbit.core import storage
from orbit.core.db import connection

class StorageFailureTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.root=Path(temp.name); self.data=self.root/'local'; self.db=self.data/'activity.db'; self.cfg=self.data/'settings.json'
        p=patch.multiple(storage,DATA_DIR=self.data,DB_PATH=self.db,CONFIG_PATH=self.cfg); p.start(); self.addCleanup(p.stop)
        storage.ensure_db()
        with connection(self.db) as con:
            con.execute("INSERT INTO events(shortcut_path,event_time,source) VALUES('sample',123,'synthetic')")
        self.cfg.write_text(json.dumps({'db_path':str(self.db)}))
        self.old_db=self.db.read_bytes(); self.old_cfg=self.cfg.read_bytes()

    def assert_original(self):
        self.assertEqual(storage.DB_PATH,self.db)
        self.assertEqual(self.db.read_bytes(),self.old_db)
        self.assertEqual(self.cfg.read_bytes(),self.old_cfg)

    def test_move_config_replace_failure(self):
        with patch.object(storage.os,'replace',side_effect=PermissionError('synthetic')):
            with self.assertRaises(PermissionError): storage.save_storage_path(self.root/'new')
        self.assert_original()
        self.assertFalse(list(self.data.glob('*.tmp')))
        self.assertEqual(storage.backup_info(self.root/'new/WindowsActivityExplorer/activity.db')[0],1)

    def test_restore_config_replace_failure(self):
        backup=storage.backup_to(self.root/'backup.db'); old=backup.read_bytes()
        with patch.object(storage.os,'replace',side_effect=PermissionError('synthetic')):
            with self.assertRaises(PermissionError): storage.restore_backup(backup,self.root/'restore')
        self.assert_original(); self.assertEqual(backup.read_bytes(),old)
        self.assertFalse(list(self.data.glob('*.tmp')))
        self.assertEqual(storage.backup_info(self.root/'restore/WindowsActivityExplorer/activity.db')[0],1)

    def test_migration_unavailable_disk_measurement(self):
        with connection(self.db,readonly=True) as con, patch.object(storage.shutil,'disk_usage',side_effect=OSError('synthetic')):
            with self.assertRaises(RuntimeError): storage._backup_before_migration(con,self.db)
        self.assert_original(); self.assertFalse(list(self.data.glob('*.bak')))

    def test_backup_cannot_publish_if_source_read_fails(self):
        dest=self.root/'backup.db'
        with patch.object(storage,'connection',side_effect=PermissionError('synthetic')):
            with self.assertRaisesRegex(RuntimeError,'incomplète'): storage.backup_to(dest)
        self.assert_original(); self.assertTrue(dest.exists())

    def test_future_backup_schema_refused_without_copy(self):
        backup=storage.backup_to(self.root/'future.db')
        with connection(backup) as con: con.execute('PRAGMA user_version=999')
        before=backup.read_bytes()
        with self.assertRaises(ValueError): storage.restore_backup(backup,self.root/'restore')
        self.assert_original(); self.assertEqual(backup.read_bytes(),before); self.assertFalse((self.root/'restore').exists())
