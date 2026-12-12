"""GA-BIS.6 regression fixtures. All data synthetic; no Windows/Chrome profile access."""
import csv
import json
import tempfile
import time
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from orbit.collectors import details, live, sources
from orbit.core import chrome_sync, history, storage
from orbit.core.db import connection
from orbit.core.privacy import Rules
from tests import qt_stubs
from orbit.ui import main, tray
from orbit.ui.annex import history_query_with_facets


class Lifecycle(unittest.TestCase):
    def test_native_override_owned_by_mainwindow(self):
        # qt_stubs historically did not implement the virtual base method.
        # Reproduce that method explicitly; a missing override fails this test.
        with patch.object(main.QMainWindow, 'closeEvent', create=True, new=Mock()) as base:
            with patch.object(main.CollectionMixin, 'handle_close_event') as controller:
                window=main.MainWindow.__new__(main.MainWindow)
                event=Mock()
                window.closeEvent(event)
                controller.assert_called_once_with(window,event)
                base.assert_not_called()

    def test_tray_reappears_or_window_recovers(self):
        w=SimpleNamespace(_quitting=False,_session_ending=False,isVisible=Mock(return_value=False),
                          tray=None,setup_tray=Mock(),restore_from_tray=Mock(),tray_hint=Mock())
        with patch.object(tray.QSystemTrayIcon,'isSystemTrayAvailable',create=True,return_value=False):
            main.MainWindow.ensure_tray_available(w)
            w.restore_from_tray.assert_called_once()
            w.setup_tray.assert_not_called()
        with patch.object(tray.QSystemTrayIcon,'isSystemTrayAvailable',create=True,return_value=True):
            main.MainWindow.ensure_tray_available(w)
            w.setup_tray.assert_called_once()
        w._quitting=True
        main.MainWindow.ensure_tray_available(w)
        w.setup_tray.assert_called_once()


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name); self.db=self.root/'orbit.db'; self.source=self.root/'History'
        storage.migrate_db(self.db)
        self.now=1700000010
        self.raw=details.EPOCH_US+1700000000*1000000
        with connection(self.source) as c:
            c.execute('CREATE TABLE urls(id INTEGER PRIMARY KEY,url TEXT,title TEXT)')
            c.execute('CREATE TABLE visits(id INTEGER PRIMARY KEY,url INTEGER,visit_time INTEGER,transition INTEGER)')
            c.execute("INSERT INTO urls VALUES(1,'https://example.test/visit?x=1','Fixture')")
            c.execute('INSERT INTO visits VALUES(1,1,?,0)',(self.raw,))
            c.execute('CREATE TABLE downloads(id INTEGER PRIMARY KEY,target_path TEXT,current_path TEXT,start_time INTEGER,end_time INTEGER,state INTEGER,received_bytes INTEGER,total_bytes INTEGER)')
            c.execute('CREATE TABLE downloads_url_chains(id INTEGER,chain_index INTEGER,url TEXT)')
            c.execute('INSERT INTO downloads VALUES(1,?,?,?,?,?,?,?)',(r'C:\Downloads\test.zip','',self.raw,self.raw+1000000,1,123,123))
            c.execute("INSERT INTO downloads_url_chains VALUES(1,0,'https://example.test/file?token=synthetic')")
        self.cache=details.ChromeCache()

    def sync(self,**kwargs):
        return details.chrome_sync_import(self.db,self.source,Rules(),now=self.now,cache=self.cache,**kwargs)

    def downloads(self):
        with connection(self.db,readonly=True) as c:
            return c.execute('SELECT target_path,display_name,event_time,note FROM events WHERE category=? ORDER BY id',(details.CAT_DOWNLOAD,)).fetchall()

    def test_downloads_are_opt_in_and_deduplicate(self):
        self.assertEqual(self.sync().inserted,1)
        self.assertFalse(self.downloads())
        self.assertEqual(self.sync(downloads=True,precision=chrome_sync.FULL).inserted,1)
        row,=self.downloads()
        self.assertEqual(row[:3],('https://example.test/file','test.zip',1700000001.0))
        self.assertIn(r'C:\Downloads\test.zip',row[3]); self.assertIn('Terminé',row[3]); self.assertIn('123 octets',row[3])
        self.assertEqual(self.sync(downloads=True,precision=chrome_sync.FULL).inserted,0)
        self.assertEqual(len(self.downloads()),1)

    def test_state_change_is_new_observation(self):
        with connection(self.source) as c: c.execute('UPDATE downloads SET state=0,end_time=0,received_bytes=0')
        self.sync(downloads=True)
        self.assertIn('En cours',self.downloads()[0][3])
        with connection(self.source) as c: c.execute('UPDATE downloads SET state=3,end_time=?,received_bytes=12',(self.raw+2000000,))
        self.assertEqual(self.sync(downloads=True).inserted,1)
        self.assertIn('Interrompu',self.downloads()[1][3])
        self.assertEqual(self.sync(downloads=True).inserted,0)

    def test_domain_exclusion_forget_redact(self):
        self.sync(downloads=True,domains=('example.test',))
        self.assertFalse(self.downloads())
        self.sync(downloads=True,precision=chrome_sync.FULL)
        self.assertEqual(storage.redact_chrome_history(self.db),2)
        row,=self.downloads(); self.assertEqual(row[0],'https://example.test'); self.assertEqual(row[1],'example.test')
        self.assertNotIn('Downloads',row[3]); self.assertEqual(storage.redact_chrome_history(self.db),0)
        self.assertEqual(storage.forget_chrome_domain(self.db,'example.test',now=self.now),2)
        self.cache.invalidate(); self.sync(downloads=True,precision=chrome_sync.FULL)
        self.assertFalse(self.downloads())

    def test_folder_exclusion_and_schema(self):
        with connection(self.source,readonly=True) as c:
            batch=details._download_batch(c,self.source,Rules.parse(r'dossier:C:\Downloads'),100,chrome_sync.FULL)
        self.assertEqual(batch.ignored,1); self.assertFalse(batch.rows)
        with connection(self.source) as c:
            c.execute('DROP TABLE downloads'); c.execute('CREATE TABLE downloads(id INTEGER)')
        result=self.sync(downloads=True)
        self.assertEqual(result.inserted,1); self.assertTrue(result.downloads_unavailable)
        self.assertTrue(self.sync(downloads=True).downloads_unavailable)

    def test_incremental_only_new_ids_and_reconcile(self):
        self.sync(); self.assertEqual(self.cache.high_id,1)
        with connection(self.source) as c:
            c.execute('INSERT INTO visits VALUES(2,1,?,0)',(self.raw+1000000,))
        prepared=details.prepare_chrome(self.db,self.source,Rules(),cache=self.cache)
        self.assertTrue(prepared.incremental); self.assertEqual(prepared.batch.found,1)
        self.assertEqual(details.commit_chrome(self.db,prepared,cache=self.cache,now=self.now).inserted,1)
        self.assertEqual(self.cache.high_id,2)
        self.cache.reconciled=time.monotonic()-901
        full=details.prepare_chrome(self.db,self.source,Rules(),cache=self.cache)
        self.assertFalse(full.incremental); self.assertEqual(full.batch.found,2)

    def test_failed_commit_does_not_advance_watermark(self):
        self.sync(); self.assertEqual(self.cache.high_id,1)
        with connection(self.source) as c: c.execute('INSERT INTO visits VALUES(2,1,?,0)',(self.raw+1000000,))
        prepared=details.prepare_chrome(self.db,self.source,Rules(),cache=self.cache)
        with patch.object(details,'_chrome_write',side_effect=OSError):
            with self.assertRaises(OSError): details.commit_chrome(self.db,prepared,cache=self.cache,now=self.now)
        self.assertEqual(self.cache.high_id,1); self.assertEqual(self.sync().inserted,1)

    def test_legacy_config_keeps_visits_only(self):
        data=dict(mode='automatic',profile='Default',domains=[],precision='full',consent_version=2,consent_at=time.time())
        (self.root/'chrome_sync.json').write_text(json.dumps(data))
        self.assertFalse(chrome_sync.load(self.root).downloads)
        cfg=chrome_sync.Settings('automatic','Default',(),chrome_sync.FULL,True)
        chrome_sync.save(self.root,cfg); self.assertEqual(chrome_sync.load(self.root),cfg)

    def test_rolling_ranges_archive_and_dynamic_facets(self):
        rows=[('recent','recent',self.now-60,live.SOURCE,live.APP,r'C:\Apps\vlc.exe',0),
              ('three','three',self.now-3*3600,details.CHROME,details.CAT_WEB,'https://example.test',0),
              ('five','five',self.now-5*3600,details.VLC,details.CAT_MEDIA,r'C:\Movies\x.mkv',0),
              ('ten','ten',self.now-10*3600,'Source nouvelle','Catégorie nouvelle','x',0),
              ('old','old',self.now-25*3600,live.SOURCE,live.APP,r'C:\Apps\other.exe',0),
              ('manual','manual',self.now-120,details.STEAM,details.CAT_GAME,'game',1)]
        with connection(self.db) as c:
            c.executemany('INSERT INTO events(shortcut_path,display_name,event_time,source,category,target_path,manual_archived) VALUES(?,?,?,?,?,?,?)',rows)
        counts=[history.query_page(self.db,history.Filters(scope=scope),now=self.now)[1] for scope in (history.SCOPE_RECENT,'last_4h','last_6h','last_12h','last_24h',history.SCOPE_ARCHIVE)]
        self.assertEqual(counts,[1,3,4,5,5,5])
        page=history.query_page(self.db,history.Filters(scope=history.SCOPE_ARCHIVE),now=self.now,include_facets=True)
        src,cat,apps=page[-1]; self.assertIn('Source nouvelle',src); self.assertIn('Catégorie nouvelle',cat)
        self.assertEqual(set(apps),{'Google Chrome','VLC','Steam','other.exe'})
        filters=history.Filters(scope=history.SCOPE_ARCHIVE,application='VLC',category=details.CAT_MEDIA)
        self.assertEqual(history.query_page(self.db,filters,now=self.now)[1],1)
        dest=self.root/'export.csv'; self.assertEqual(history.export_filtered(self.db,dest,filters,now=self.now),1)
        self.assertIn('x.mkv',dest.read_text(encoding='utf-8-sig'))

    def test_facet_cache_refresh_scope_and_ui_population(self):
        query=history_query_with_facets()
        result=query(self.db,history.Filters(),today=date.today(),now=self.now)
        self.assertEqual(result[-1],((),(),()))
        self.sync()
        result=query(self.db,history.Filters(scope='last_4h'),today=date.today(),now=self.now)
        self.assertIn('Google Chrome',result[-1][2])
        from tests.qt_stubs import ComboBoxStub
        w=SimpleNamespace(source_filter=ComboBoxStub(),event_filter=ComboBoxStub(),application_filter=ComboBoxStub())
        for c in vars(w).values(): c.addItems(['Tout'])
        main.MainWindow.update_history_facets(w,result[-1])
        self.assertIn('Google Chrome',w.application_filter.items)
        w.application_filter.setCurrentText('Google Chrome')
        main.MainWindow.update_history_facets(w,((),(),()))
        self.assertEqual(w.application_filter.currentText(),'Google Chrome')
