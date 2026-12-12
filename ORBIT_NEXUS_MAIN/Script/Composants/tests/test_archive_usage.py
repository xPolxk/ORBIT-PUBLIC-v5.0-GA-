import csv
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from orbit.core import history, storage
from orbit.core.db import connection
from orbit.core.usage import Usage
from orbit.collectors import live, sources
from tests.controller_fixture import live_window
from tests import qt_stubs
from orbit.ui import main, preferences


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / 'activity.db'
        for key, value in {'DATA_DIR': self.root, 'DB_PATH': self.db, 'CONFIG_PATH': self.root / 'settings.json'}.items():
            p = patch.object(storage, key, value)
            p.start(); self.addCleanup(p.stop)
        storage.ensure_db()
        self.now = 1800000000
        for key, offset in [('recent', -7199), ('boundary', -7200), ('old', -7201), ('unknown', None)]:
            with connection(self.db) as con:
                con.execute(sources._INSERT_SQL, (key, 'C:\\'+key, key, self.now+offset if offset is not None else 0,
                            sources.SRC_RECENT_LNK, sources.REL_MEDIUM, sources.CAT_FILE_OPENED, ''))

    def names(self, scope, now=None, **kwargs):
        f = history.Filters(scope=scope, **kwargs)
        return [r[3] for r in history.query_page(self.db, f, now=self.now if now is None else now)[0]]

    def test_exact_boundary_and_unknown(self):
        self.assertEqual(self.names(history.SCOPE_RECENT), ['recent'])
        self.assertEqual(self.names(history.SCOPE_ARCHIVE), ['boundary','old','unknown'])
        self.assertEqual(len(self.names(history.SCOPE_ALL)),4)

    def test_archive_ages_without_writing(self):
        before = self.db.read_bytes()
        self.assertEqual(self.names(history.SCOPE_RECENT,self.now+1),[])
        self.assertEqual(len(self.names(history.SCOPE_ARCHIVE,self.now+1)),4)
        self.assertEqual(self.db.read_bytes(),before)

    def test_archive_combines_filters(self):
        self.assertEqual(self.names(history.SCOPE_ARCHIVE,term='old'),['old'])
        self.assertEqual(self.names(history.SCOPE_ARCHIVE,period=history.UNKNOWN_DATE),['unknown'])
        self.assertEqual(self.names(history.SCOPE_ARCHIVE,category=live.APP),[])

    def test_export_archive_same_cutoff(self):
        dest = self.root/'archive.csv'
        self.assertEqual(history.export_filtered(self.db,dest,history.Filters(scope=history.SCOPE_ARCHIVE),now=self.now),3)
        with dest.open(encoding='utf-8-sig',newline='') as f:
            self.assertEqual([r[1] for r in list(csv.reader(f,delimiter=';'))[1:]],['boundary','old','unknown'])

    def test_ids_are_stable_across_scopes(self):
        def ids(scope, now):
            return {r[3]:r[-1] for r in history.query_page(self.db,history.Filters(scope=scope),now=now,include_ids=True)[0]}
        self.assertEqual(ids(history.SCOPE_RECENT,self.now)['recent'],ids(history.SCOPE_ARCHIVE,self.now+1)['recent'])

    def test_no_destructive_migration(self):
        storage.ensure_db()
        self.assertEqual(len(self.names(history.SCOPE_ALL)),4)

    def test_manual_archive_selected_preserves_data_and_dates(self):
        rid = history.query_page(self.db, history.Filters(scope=history.SCOPE_RECENT), now=self.now, include_ids=True)[0][0][-1]
        original = history.query_page(self.db, history.Filters(), now=self.now, include_ids=True)[0]
        self.assertEqual(history.archive_recent(self.db, [rid,rid], now=self.now),1)
        self.assertEqual(self.names(history.SCOPE_RECENT),[])
        self.assertEqual(self.names(history.SCOPE_ARCHIVE),['recent','boundary','old','unknown'])
        self.assertEqual(history.query_page(self.db, history.Filters(), now=self.now, include_ids=True)[0],original)
        storage.ensure_db()
        self.assertEqual(self.names(history.SCOPE_RECENT),[])
        self.assertEqual(history.restore_manual_archive(self.db,[rid]),1)
        self.assertEqual(self.names(history.SCOPE_RECENT),['recent'])

    def test_archive_all_recent_and_new_entries(self):
        self.assertEqual(history.archive_recent(self.db, now=self.now),1)
        self.assertEqual(history.archive_recent(self.db, now=self.now),0)
        with connection(self.db) as con:
            con.execute(sources._INSERT_SQL, ('new','C:/new','new',self.now,sources.SRC_RECENT_LNK,sources.REL_MEDIUM,sources.CAT_FILE_OPENED,''))
        self.assertEqual(self.names(history.SCOPE_RECENT),['new'])
        self.assertEqual(self.names(history.SCOPE_ARCHIVE),['recent','boundary','old','unknown'])

    def test_archive_empty_or_old_selection_does_nothing(self):
        old_ids = [r[-1] for r in history.query_page(self.db, history.Filters(scope=history.SCOPE_ARCHIVE), now=self.now, include_ids=True)[0]]
        self.assertEqual(history.archive_recent(self.db, [], now=self.now),0)
        self.assertEqual(history.archive_recent(self.db, old_ids, now=self.now),0)
        self.assertEqual(history.restore_manual_archive(self.db,old_ids),0)
        self.assertEqual(self.names(history.SCOPE_RECENT),['recent'])

    def test_restore_after_automatic_boundary_remains_archive(self):
        rid = history.query_page(self.db, history.Filters(scope=history.SCOPE_RECENT), now=self.now, include_ids=True)[0][0][-1]
        history.archive_recent(self.db,[rid],now=self.now)
        self.assertEqual(history.restore_manual_archive(self.db,[rid]),1)
        self.assertEqual(self.names(history.SCOPE_RECENT,self.now+1),[])
        self.assertEqual(len(self.names(history.SCOPE_ARCHIVE,self.now+1)),4)

    def test_manual_archive_backup_and_export(self):
        history.archive_recent(self.db, now=self.now)
        backup = storage.backup_to(self.root/'manual.db')
        self.assertEqual(history.query_page(backup,history.Filters(scope=history.SCOPE_ARCHIVE),now=self.now)[1],4)
        self.assertEqual(history.export_filtered(self.db,self.root/'manual.csv',history.Filters(scope=history.SCOPE_ARCHIVE),now=self.now),4)
        self.assertEqual(self.names(history.SCOPE_ARCHIVE,term='recent'),['recent'])

    def test_manual_archive_rollback(self):
        with connection(self.db) as con:
            con.execute("CREATE TRIGGER fail_archive BEFORE UPDATE OF manual_archived ON events BEGIN SELECT RAISE(ABORT, 'simulated failure'); END")
        import sqlite3
        with self.assertRaises(sqlite3.DatabaseError):
            history.archive_recent(self.db,now=self.now)
        self.assertEqual(self.names(history.SCOPE_RECENT),['recent'])

    def test_batch_selection_aliases_and_missing_ids(self):
        rid = history.query_page(self.db, history.Filters(scope=history.SCOPE_RECENT), now=self.now, include_ids=True)[0][0][-1]
        self.assertEqual(history.archive_recent(self.db, [rid,str(rid),-1,None], now=self.now),1)
        self.assertEqual(history.archive_recent(self.db, [rid], now=self.now),0)
        self.assertEqual(history.restore_manual_archive(self.db,[rid,str(rid),-1,None]),1)
        self.assertEqual(history.restore_manual_archive(self.db,[]),0)

    def test_batch_failure_rolls_back_earlier_updates(self):
        import sqlite3
        with connection(self.db) as con:
            con.execute(sources._INSERT_SQL, ('later','C:/later','later',self.now,sources.SRC_RECENT_LNK,sources.REL_MEDIUM,sources.CAT_FILE_OPENED,''))
            ids = [r[0] for r in con.execute("SELECT id FROM events WHERE display_name IN ('recent','later') ORDER BY id")]
            con.execute("CREATE TRIGGER fail_later BEFORE UPDATE OF manual_archived ON events WHEN NEW.display_name='later' BEGIN SELECT RAISE(ABORT, 'simulated failure'); END")
        with self.assertRaises(sqlite3.DatabaseError):
            history.archive_recent(self.db,ids,now=self.now)
        self.assertEqual(self.names(history.SCOPE_RECENT),['later','recent'])

    def test_backup_copies_whole_base_and_refuses_overwrite(self):
        destination = self.root / 'backup.db'
        self.assertEqual(storage.backup_to(destination),destination)
        self.assertEqual(history.query_page(destination,history.Filters())[1],4)
        with self.assertRaises(FileExistsError):
            storage.backup_to(destination)
        with self.assertRaises(FileExistsError):
            storage.backup_to(self.db)
        self.assertEqual(history.query_page(destination,history.Filters())[1],4)

    def test_backup_bad_extension_and_missing_source(self):
        with self.assertRaises(ValueError):
            storage.backup_to(self.root/'backup.csv')
        with patch.object(storage,'DB_PATH',self.root/'missing.db'):
            with self.assertRaises(FileNotFoundError):
                storage.backup_to(self.root/'backup.db')
        self.assertFalse((self.root/'backup.db').exists())

    def test_lock_path_is_independent_of_custom_storage(self):
        self.assertEqual(preferences.instance_lock_path(),str(self.root/'orbit-instance.lock'))
        with patch.object(storage,'DB_PATH',self.root/'other'/'activity.db'):
            self.assertEqual(preferences.instance_lock_path(),str(self.root/'orbit-instance.lock'))


class UsageTests(unittest.TestCase):
    def setUp(self):
        self.usage = Usage()
        self.a = live.Observation(1,1,r'C:\Program Files\Spotify.exe')
        self.b = live.Observation(2,2,r'C:\Program Files\chrome.exe')

    def test_counts_only_matching_consecutive_samples(self):
        for o,t in [(self.a,0),(self.a,1),(self.b,2),(self.b,3),(self.a,4),(self.a,5)]:
            self.usage.sample(o,t)
        self.assertEqual(dict(self.usage.ranked()),{'spotify.exe':2,'chrome.exe':1})

    def test_gaps_and_unknown_never_inferred(self):
        for o,t in [(self.a,0),(self.a,100),(None,101),(self.a,102),(self.a,103)]:
            self.usage.sample(o,t)
        self.assertEqual(dict(self.usage.ranked()),{'spotify.exe':1})

    def test_pause_resume_and_clear(self):
        self.usage.sample(self.a,0)
        self.usage.sample(self.a,1)
        self.usage.interrupt()
        self.usage.sample(self.a,2)
        self.assertEqual(dict(self.usage.ranked()),{'spotify.exe':1})
        self.usage.clear()
        self.usage.sample(self.a,3)
        self.assertEqual(self.usage.ranked(),[])


class ViewTests(unittest.TestCase):
    def test_paused_and_nonfirst_page_no_auto_render(self):
        w=SimpleNamespace(view_paused=True,current_page=0,isVisible=Mock(return_value=True),isMinimized=Mock(return_value=False),refresh_table=Mock(),_last_auto_refresh=0)
        main.MainWindow.refresh_automatic(w)
        w.view_paused=False; w.current_page=1
        main.MainWindow.refresh_automatic(w)
        w.refresh_table.assert_not_called()

    def test_resume_refreshes(self):
        w=SimpleNamespace(view_paused=True,pause_view=Mock(),refresh_table=Mock())
        main.MainWindow.set_view_paused(w,False)
        self.assertFalse(w.view_paused)
        w.refresh_table.assert_called_once()

    def test_hidden_poll_samples_without_render(self):
        observation=live.Observation(1,1,r'C:\app.exe')
        w = live_window()
        w.collector.session.poll.return_value=1
        with patch.object(main.live,'foreground',return_value=observation):
            main.MainWindow.poll_live(w)
        w.collector.usage.sample.assert_called_once_with(observation)
        w.refresh_automatic.assert_not_called()

    def test_preferences_explicit_ini_file(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(storage,'DATA_DIR',Path(tmp)), patch.object(preferences,'QSettings',wraps=preferences.QSettings) as ctor:
            preferences.settings()
            self.assertEqual(ctor.call_args.args[0],str(Path(tmp)/'interface.ini'))
            self.assertEqual(len(ctor.call_args.args),2)

    def test_recent_setting_unavailable_is_not_assumed_off(self):
        with patch.object(sources,'winreg',None):
            self.assertIn('indisponible',sources.recent_setting_status())

if __name__ == '__main__':
    unittest.main()
