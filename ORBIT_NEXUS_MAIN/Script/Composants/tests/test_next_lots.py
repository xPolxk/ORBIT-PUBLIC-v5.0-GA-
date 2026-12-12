import sys
import tempfile
import unittest
from pathlib import Path
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock, patch
from orbit.core import analytics, storage
from orbit.core.db import connection
from orbit.core.usage import IntervalBuffer, Usage
from orbit.collectors import sources, live
from tests.test_collect_live import shell_link


class BatchTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.db=Path(temp.name)/'activity.db'
        with connection(self.db) as con: analytics.ensure_schema(con)
        self.clock=Mock(return_value=0)
        self.writer=Mock(wraps=analytics.record_intervals)
        self.dest=self.db
        self.buf=IntervalBuffer(lambda:self.dest,self.writer,self.clock)
    def test_batch_is_persisted_atomically_at_limit(self):
        for i in range(14): self.buf('s','a',i,i+1)
        self.writer.assert_not_called()
        self.buf('s','a',14,15)
        self.writer.assert_called_once()
        with connection(self.db) as con:
            self.assertEqual(con.execute('SELECT app,start,end FROM usage_spans').fetchall(), [('a',0.,15.)])
    def test_invalid_batch_is_all_or_nothing(self):
        with self.assertRaises(ValueError):
            analytics.record_intervals(self.db,[('s','a',1,2),('s','a',3,20)])
        with connection(self.db) as con: self.assertEqual(con.execute('SELECT count(*) FROM usage_spans').fetchone()[0],0)
    def test_time_flush_even_without_new_interval(self):
        self.buf('s','a',1,2)
        self.clock.return_value=15
        self.buf.flush_due()
        self.writer.assert_called_once()
    def test_retry_unchanged_batch_and_original_destination(self):
        self.buf('s','a',1,2)
        self.writer.side_effect=OSError('locked')
        with self.assertRaises(OSError): self.buf.flush()
        self.dest=self.db.with_name('other.db')
        with self.assertRaises(OSError): self.buf('s','a',2,3)
        self.assertEqual(len(self.buf.pending),1)
        self.writer.side_effect=None
        self.buf.flush()
        self.assertEqual(self.writer.call_args.args[0],self.db)
        self.assertFalse(self.buf.pending)
        self.assertFalse(self.dest.exists())
    def test_clear_discards_old_pending_intervals(self):
        u=Usage(self.buf); self.buf('s','a',1,2); u.clear(); u.flush()
        self.writer.assert_not_called()
    def test_duration_bound_at_slow_sample_rate(self):
        for i in range(8): self.buf('s','a',i*2.5,(i+1)*2.5)
        self.assertTrue(all(sum(e-s for _,_,s,e in call.args[1]) <= 15 for call in self.writer.call_args_list))
        self.assertLessEqual(sum(e-s for _,_,s,e in self.buf.pending),15)


class SourceSafetyTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.root=Path(temp.name); self.db=self.root/'activity.db'; self.recent=self.root/'Recent'; self.recent.mkdir()
        with patch.object(storage,'DB_PATH',self.db): storage.migrate_db()
    def test_special_paths_never_probed(self):
        for path in (r'\\server\share\demo.txt',r'\\?\C:\demo.txt',r'\\.\C:\demo.txt'):
            self.assertFalse(sources.local_path_candidate(path))
        target=r'\\server\share\demo.txt'
        (self.recent/'a.lnk').write_bytes(shell_link(target))
        with patch.object(sources,'recent_directory',return_value=self.recent), patch.object(sources,'HAS_WIN32COM',False), patch.object(sources.os.path,'exists',side_effect=AssertionError('no target probe')):
            self.assertEqual(sources.scan_recent_lnk(self.db),1)
        with connection(self.db) as con:
            row=con.execute('SELECT target_path,reliability,note FROM events').fetchone()
        self.assertEqual(row[:2],(target,sources.REL_LOW)); self.assertIn('non vérifiée',row[2])
    def test_diagnostic_counts_without_names(self):
        (self.recent/'secret.lnk').write_bytes(b'a')
        (self.recent/'AutomaticDestinations').mkdir()
        (self.recent/'AutomaticDestinations'/'private.automaticDestinations-ms').write_bytes(b'x')
        with patch.object(sources,'recent_directory',return_value=self.recent): text=sources.recent_inventory()
        self.assertIn('2 éléments, 1 raccourcis',text); self.assertIn('AutomaticDestinations : 1',text)
        self.assertNotIn('secret',text); self.assertNotIn('private',text)
    def test_folder_reliability_is_medium(self):
        o=live.Observation(1,2,r'C:\Windows\explorer.exe',r'C:\Test')
        live.Session().observe(self.db,o,1)
        with connection(self.db) as con: rel,note=con.execute('SELECT reliability,note FROM events').fetchone()
        self.assertEqual(rel,sources.REL_MEDIUM); self.assertIn('Onglet actif',note)
    def test_desktop_not_observed(self):
        gui=SimpleNamespace(GetForegroundWindow=lambda:123,GetClassName=lambda _: 'Shell_TrayWnd')
        proc=Mock()
        with patch.dict(sys.modules,{'win32gui':gui,'win32process':proc}):
            self.assertIsNone(live._foreground_windows())
        proc.GetWindowThreadProcessId.assert_not_called()

    def test_existing_shortcut_not_reparsed_after_scan(self):
        (self.recent/'a.lnk').write_bytes(shell_link(r'C:\Demo.txt'))
        with patch.object(sources,'recent_directory',return_value=self.recent), patch.object(sources,'HAS_WIN32COM',False):
            self.assertEqual(sources.scan_recent_lnk(self.db),1)
            with patch.object(sources,'parse_shell_link',side_effect=AssertionError('already cached')):
                self.assertEqual(sources.scan_recent_lnk(self.db),0)
        self.assertIn('aucune relecture',sources.LAST_REPORTS[sources.SRC_RECENT_LNK].detail)


class PrivacyAndRestoreTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.root=Path(temp.name); self.db=self.root/'activity.db'; self.recent=self.root/'Recent'; self.recent.mkdir()
        for name,value in [('DB_PATH',self.db),('DATA_DIR',self.root),('CONFIG_PATH',self.root/'settings.json')]:
            p=patch.object(storage,name,value); p.start(); self.addCleanup(p.stop)
        p=patch.object(sources,'EXCLUSIONS',sources.Rules()); p.start(); self.addCleanup(p.stop)
        storage.migrate_db()
    def test_exclusion_lexical_and_fail_closed_for_unknown_folder(self):
        rules=sources.Rules.parse('app:Chrome.EXE\ndossier:C:\\Private')
        self.assertTrue(rules.excludes(r'C:\Program Files\Chrome.exe'))
        self.assertTrue(rules.excludes(r'c:\private\sub\a.txt'))
        self.assertFalse(rules.excludes(r'C:\Private2\a.txt'))
        self.assertTrue(rules.excludes(name='unknown.txt'))
        self.assertFalse(rules.excludes(r'D:\Private\a.txt'))
        with self.assertRaises(ValueError): sources.Rules.parse('dossier:relative')
    def test_rules_persist_and_invalid_input_does_not_replace(self):
        storage.save_privacy_rules('app:chrome.exe')
        with self.assertRaises(ValueError): storage.save_privacy_rules('incorrect')
        self.assertEqual(storage.read_privacy_rules(),'app:chrome.exe')
        self.assertTrue(sources.EXCLUSIONS.excludes(r'C:\Chrome.exe'))
    def test_exclusions_apply_to_references_and_live(self):
        storage.save_privacy_rules('app:chrome.exe\ndossier:C:\\Private')
        (self.recent/'private.lnk').write_bytes(shell_link(r'C:\Private\secret.txt'))
        (self.recent/'unknown.lnk').write_bytes(shell_link())
        (self.recent/'public.lnk').write_bytes(shell_link(r'C:\Public\a.txt'))
        with patch.object(sources,'recent_directory',return_value=self.recent),patch.object(sources,'HAS_WIN32COM',False):
            self.assertEqual(sources.scan_recent_lnk(self.db),1)
        session=live.Session()
        self.assertEqual(session.observe(self.db,live.Observation(1,2,r'C:\chrome.exe'),1),0)
        with connection(self.db) as con:
            self.assertEqual(con.execute('SELECT target_path FROM events').fetchall(),[(r'C:\Public\a.txt',)])
    def test_restore_copies_preserves_original_and_refuses_overwrite(self):
        from orbit.core import history
        live.Session().observe(self.db,live.Observation(1,2,r'C:\example.exe'),1)
        backup=storage.backup_to(self.root/'backup.db')
        live.Session().observe(self.db,live.Observation(2,3,r'C:\other.exe'),2)
        orig=self.db.read_bytes(); saved=backup.read_bytes()
        dest=storage.restore_backup(backup,self.root/'restored')
        self.assertEqual(storage.DB_PATH,dest)
        self.assertEqual(history.query_page(dest,history.Filters())[1],1)
        self.assertEqual(self.db.read_bytes(),orig); self.assertEqual(backup.read_bytes(),saved)
        with self.assertRaises(FileExistsError): storage.restore_backup(backup,self.root/'restored')
        self.assertEqual(storage.DB_PATH,dest)
    def test_corrupt_backup_does_not_switch(self):
        invalid=self.root/'bad.db'; invalid.write_bytes(b'not sqlite')
        with self.assertRaises(Exception): storage.restore_backup(invalid,self.root/'restored')
        self.assertEqual(storage.DB_PATH,self.db)
        self.assertFalse((self.root/'restored').exists())
    def test_anonymous_export_and_cancel_preserves_destination(self):
        from orbit.core import history
        live.Session().observe(self.db,live.Observation(1,2,r'C:\Users\Private\secret.exe'),1)
        dest=self.root/'export.csv'
        history.export_filtered(self.db,dest,history.Filters(),anonymize=True)
        contents=dest.read_text(encoding='utf-8-sig')
        self.assertNotIn('secret.exe',contents); self.assertNotIn('Private',contents)
        with self.assertRaises(history.ExportCancelled):
            history.export_filtered(self.db,dest,history.Filters(),cancelled=lambda:True)
        self.assertEqual(dest.read_text(encoding='utf-8-sig'),contents)
    def test_previous_period_uses_calendar_not_current_interval(self):
        d=date(2026,12,6); start,end=analytics.period_bounds(d,'7 jours')
        last,prev=analytics.previous_period(self.db,d,'7 jours')
        self.assertEqual(last,date(2026,11,29)); self.assertEqual(prev['traces'],0)
        self.assertEqual(analytics.period_bounds(last,'7 jours')[1],start)

    def test_idle_only_filters_duration_and_unknown_is_not_counted(self):
        self.assertTrue(live.duration_allowed(0,lambda:None))
        self.assertTrue(live.duration_allowed(5,lambda:299.9))
        self.assertFalse(live.duration_allowed(5,lambda:300))
        self.assertFalse(live.duration_allowed(5,lambda:None))
        storage.save_idle_minutes(5); self.assertEqual(storage.read_idle_minutes(),5)
        with self.assertRaises(ValueError): storage.save_idle_minutes(-1)
        self.assertEqual(storage.read_idle_minutes(),5)
