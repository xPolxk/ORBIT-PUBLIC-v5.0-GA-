"""Tests de l'assistant de validation : données entièrement synthétiques."""
import tempfile
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
from scripts import validate_copy as validation
from orbit.core import storage
from orbit.core.db import connection
from orbit.collectors import sources
from tests.test_migration import make_v1_db


class ValidationCopyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.original = self.root / 'original.db'
        self.workspace = self.root / 'isolated'
        self.workspace.mkdir()
        self.previous = storage.DB_PATH

    def test_legacy_copy_preserves_source_and_dates(self):
        make_v1_db(self.original, [('x', 'C:/PRIVATE/test.txt', 123, sources.SRC_RECENT_LNK),
                                   ('y', 'C:/PRIVATE/other.txt', 456, sources.SRC_JUMPLIST)])
        before = self.original.read_bytes()
        messages = []
        target = validation.validate(self.original, self.workspace, messages.append)
        self.assertEqual(self.original.read_bytes(), before)
        self.assertEqual(storage.DB_PATH, self.previous)
        self.assertEqual(len(list(target.parent.glob('*.bak'))), 1)
        with connection(target) as con:
            self.assertEqual(con.execute('SELECT event_time FROM events ORDER BY id').fetchall(), [(123,), (0,)])
        self.assertNotIn('PRIVATE', '\n'.join(messages))

    def test_current_copy_checks_restart_and_archives_usage(self):
        with patch.object(storage, 'DB_PATH', self.original):
            storage.migrate_db()
        with connection(self.original) as con:
            con.execute('INSERT INTO events(shortcut_path,event_time,source,manual_archived) VALUES(?,?,?,1)', ('x', 123, sources.SRC_RECENT_LNK))
            con.execute('INSERT INTO usage_spans(session,app,start,end) VALUES(?,?,?,?)', ('session','test.exe',123,124))
        before = self.original.read_bytes()
        messages = []
        target = validation.validate(self.original, self.workspace, messages.append)
        self.assertEqual(self.original.read_bytes(), before)
        self.assertEqual(list(target.parent.glob('*.bak')), [])
        self.assertIn('migration historique non retestée', '\n'.join(messages))
        self.assertEqual(validation.snapshot(target)['full'], validation.snapshot(self.original)['full'])
        self.assertEqual(validation.snapshot(target)['usage'], validation.snapshot(self.original)['usage'])

    def test_sidecar_blocks_copy(self):
        make_v1_db(self.original, [])
        Path(str(self.original) + '-wal').touch()
        with self.assertRaises(ValueError):
            validation.copy_offline(self.original, self.workspace / 'copy.db')
        self.assertFalse((self.workspace / 'copy.db').exists())

    def test_existing_copy_never_overwritten(self):
        make_v1_db(self.original, [])
        dest = self.workspace / 'copy.db'
        dest.write_bytes(b'keep')
        with self.assertRaises(FileExistsError):
            validation.copy_offline(self.original, dest)
        self.assertEqual(dest.read_bytes(), b'keep')

    def test_low_disk_space_blocks_copy(self):
        make_v1_db(self.original, [])
        with patch.object(validation.shutil, 'disk_usage', return_value=SimpleNamespace(free=0)):
            with self.assertRaises(ValueError):
                validation.copy_offline(self.original, self.workspace / 'copy.db')
        self.assertFalse((self.workspace / 'copy.db').exists())

    def test_unexpected_date_change_fails_validation(self):
        make_v1_db(self.original, [('x', 'C:/file.txt', 123, sources.SRC_RECENT_LNK)])
        original_migrate = storage.migrate_db
        def faulty():
            original_migrate()
            with connection(storage.DB_PATH) as con:
                con.execute('UPDATE events SET event_time=999')
        with patch.object(storage, 'migrate_db', side_effect=faulty):
            with self.assertRaisesRegex(RuntimeError, 'modifiés'):
                validation.validate(self.original, self.workspace, lambda _: None)
        self.assertEqual(storage.DB_PATH, self.previous)
        with connection(self.original) as con:
            self.assertEqual(con.execute('SELECT event_time FROM events').fetchone()[0], 123)

    def test_fresh_process_with_isolated_localappdata(self):
        make_v1_db(self.original, [('x', 'C:/PRIVATE/test.txt', 123, sources.SRC_RECENT_LNK)])
        before = self.original.read_bytes()
        env = dict(os.environ, LOCALAPPDATA=str(self.workspace), APPDATA=str(self.workspace))
        result = subprocess.run([sys.executable, '-c',
                                 'from scripts.validate_copy import validate; import sys; validate(sys.argv[1], sys.argv[2])',
                                 str(self.original), str(self.workspace)],
                                cwd=validation.ROOT, env=env, capture_output=True, text=True, encoding='utf-8', timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.original.read_bytes(), before)
        self.assertTrue((self.workspace / 'WindowsActivityExplorer' / 'activity.db').is_file())
        self.assertTrue((self.workspace / 'WindowsActivityExplorer' / 'activity.log').is_file())


class SimpleValidationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.local = Path(tmp.name)
        self.data = self.local / 'WindowsActivityExplorer'
        self.data.mkdir()
        self.source = self.data / 'activity.db'
        self.report = self.local / 'VALIDATION_RESULTAT.txt'
        self.lock = unittest.mock.Mock()
        make_v1_db(self.source, [('x', 'C:/PRIVATE/test.txt', 123, sources.SRC_RECENT_LNK)])

    def run_simple(self, **kwargs):
        return validation.run_simple(self.local, self.report, check_drive=lambda _: True,
                                     lock_factory=lambda _: self.lock, **kwargs)

    def test_no_prompt_default_and_private_report(self):
        before = self.source.read_bytes()
        old_local = os.environ.get('LOCALAPPDATA')
        with patch('builtins.input', side_effect=AssertionError('unexpected prompt')):
            self.assertEqual(self.run_simple(), 0)
        self.assertEqual(self.source.read_bytes(), before)
        self.assertEqual(os.environ.get('LOCALAPPDATA'), old_local)
        self.lock.unlock.assert_called_once()
        report = self.report.read_text(encoding='utf-8')
        self.assertIn('RÉSULTAT : OK', report)
        self.assertNotIn('PRIVATE', report)
        self.assertNotIn(str(self.local), report)

    def test_configured_storage_detected(self):
        import json
        other = self.local / 'custom'
        other.mkdir()
        source = other / 'activity.db'
        make_v1_db(source, [])
        (self.data / 'settings.json').write_text(json.dumps({'db_path': str(source)}), encoding='utf-8')
        self.assertEqual(self.run_simple(), 0)
        self.assertIn('traces : 0', self.report.read_text(encoding='utf-8'))

    def test_lock_failure_report_and_no_copy(self):
        def busy(_):
            raise RuntimeError('PRIVATE')
        self.report.write_text('old success', encoding='utf-8')
        self.assertEqual(validation.run_simple(self.local, self.report, check_drive=lambda _: True, lock_factory=busy), 1)
        report = self.report.read_text(encoding='utf-8')
        self.assertIn('ÉCHEC', report)
        self.assertNotIn('PRIVATE', report)
        self.assertFalse((self.local / 'ORBIT_VALIDATION').exists())

    def test_sidecar_report_releases_lock(self):
        Path(str(self.source) + '-wal').touch()
        self.assertEqual(self.run_simple(), 1)
        self.assertIn('transactions SQLite', self.report.read_text(encoding='utf-8'))
        self.lock.unlock.assert_called_once()
        self.assertFalse((self.local / 'ORBIT_VALIDATION').exists())

    def test_report_replacement_does_not_modify_link_target(self):
        # os.replace replaces a directory entry, not its old linked content.
        original = self.source.read_bytes()
        try:
            os.link(self.source, self.report)
        except OSError:
            self.skipTest('Liens physiques non disponibles')
        validation.write_report(self.report, ['test'])
        self.assertEqual(self.source.read_bytes(), original)
        self.assertEqual(self.report.read_text(encoding='utf-8'), 'test\n')

    def test_odk_cleanup_removes_only_new_copy(self):
        original=self.source.read_bytes()
        work=self.local/'odk-owned'; work.mkdir()
        older=work/'older'; older.mkdir(); (older/'keep').write_bytes(b'KEEP')
        self.assertEqual(self.run_simple(retain_copy=False,workspace_root=work),0)
        self.assertEqual(self.source.read_bytes(),original)
        self.assertEqual(list(work.iterdir()),[older]); self.assertEqual((older/'keep').read_bytes(),b'KEEP')
        self.assertIn('RÉSULTAT : OK',self.report.read_text(encoding='utf-8'))

    def test_odk_cleanup_failure_not_success(self):
        from unittest.mock import patch
        work=self.local/'odk-owned'; work.mkdir()
        with patch.object(validation.shutil,'rmtree',side_effect=PermissionError('PRIVATE')):
            self.assertEqual(self.run_simple(retain_copy=False,workspace_root=work),1)
        text=self.report.read_text(encoding='utf-8')
        self.assertIn('copie privée temporaire non supprimée',text)
        self.assertNotIn('RÉSULTAT : OK',text); self.assertNotIn('PRIVATE',text)
