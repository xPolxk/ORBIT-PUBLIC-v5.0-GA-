"""Synthetic, local sources only; no real user profile or Windows processes."""
import hashlib
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
from orbit.collectors import details, sources
from orbit.core import storage, history
from orbit.core.db import connection
from orbit.core.privacy import Rules

STAMP=1_700_000_000


class DetailImports(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.db=self.root/'activity.db'
        with patch.object(storage,'DB_PATH',self.db):
            storage.ensure_db()
        self.rules=Rules()

    def rows(self):
        with connection(self.db) as con:
            return con.execute('SELECT target_path,display_name,event_time,source,category,reliability,note FROM events ORDER BY id').fetchall()

    def chrome_fixture(self):
        file=self.root/'History'
        with connection(file) as con:
            con.execute('CREATE TABLE urls(id INTEGER PRIMARY KEY,url TEXT)')
            con.execute('CREATE TABLE visits(id INTEGER PRIMARY KEY,url INTEGER,visit_time INTEGER,transition INTEGER)')
            con.executemany('INSERT INTO urls VALUES(?,?)',[(1,'https://example.test/films?secret=XYZ#fragment'),(2,'chrome://settings/'),(3,'https://user:password@example.test/x'),(4,'https://example.test/frame')])
            raw=details.EPOCH_US+STAMP*1_000_000
            con.executemany('INSERT INTO visits VALUES(?,?,?,?)',[(1,1,raw,0),(2,1,raw+1_000_000,1),(3,2,raw,0),(4,3,raw,0),(5,4,raw,3),(6,1,0,0)])
        return file

    def test_chrome_exact_visit_dates_without_query_and_no_source_write(self):
        path=self.chrome_fixture()
        digest=hashlib.sha256(path.read_bytes()).digest()
        result=details.chrome_import(self.db,path,self.rules,now=STAMP+5)
        self.assertEqual((result.found,result.inserted,result.ignored),(5,2,3))
        self.assertEqual(hashlib.sha256(path.read_bytes()).digest(),digest)
        self.assertEqual([r[2] for r in self.rows()],[STAMP+1,STAMP])
        self.assertTrue(all(r[0]=='https://example.test' and r[1]=='example.test' and r[3]==details.CHROME and r[4]==details.CAT_WEB for r in self.rows()))
        self.assertNotIn('secret',str(self.rows()))
        self.assertEqual(details.chrome_import(self.db,path,self.rules,now=STAMP+5).inserted,0)
        self.assertEqual(len(self.rows()),2)
        self.assertEqual(list(self.root.glob('History-*')),[])

    def test_chrome_refuses_active_sidecar_and_wrong_profile_file(self):
        path=self.chrome_fixture()
        (self.root/'History-wal').write_bytes(b'pending')
        with self.assertRaises(ValueError):
            details.chrome_import(self.db,path,self.rules,now=STAMP+5)
        with self.assertRaises(ValueError):
            details.chrome_import(self.db,self.db,self.rules)
        self.assertEqual(self.rows(),[])

    def test_chrome_limit_and_exclusion(self):
        path=self.chrome_fixture()
        with self.assertRaises(ValueError):
            details.chrome_import(self.db,path,Rules.parse('app:chrome.exe'),now=STAMP+5)
        result=details.chrome_import(self.db,path,self.rules,now=STAMP+5,limit=1)
        self.assertTrue(result.limited)
        self.assertEqual(result.inserted,1)

    def test_chrome_rejects_bad_schema_and_changed_source(self):
        path=self.root/'History'
        with connection(path) as con:
            con.execute('CREATE TABLE visits(id INT)')
        with self.assertRaises(ValueError): details.chrome_import(self.db,path,self.rules)
        path.unlink()  # synthetic temporary file only
        path=self.chrome_fixture()
        with patch.object(details,'_signature',side_effect=[(1,2,3),(1,3,3)]):
            with self.assertRaises(ValueError): details.chrome_import(self.db,path,self.rules,now=STAMP+5)
        self.assertEqual(self.rows(),[])

    def test_url_filter(self):
        for raw in ('file:///C:/test','javascript:alert(1)','https://u:p@example.test/','http://','https://example.test:bad','https://a.test/\nabc'):
            self.assertIsNone(details.safe_url(raw),raw)
        self.assertEqual(details.safe_url('https://example.test:8443/path?q=1#x'),'https://example.test')

    def manifest(self, folder, appid, text):
        (folder/f'appmanifest_{appid}.acf').write_text(text,encoding='utf-8')

    def test_steam_dedup_and_lastplayed_only(self):
        folder=self.root/'steamapps'; folder.mkdir()
        self.manifest(folder,42,'"AppState" { "appid" "42" "name" "Jeu \\"A\\"" "LastPlayed" "1700000000" "InstalledDepots" { "42" { "LastPlayed" "1" } } }')
        self.manifest(folder,43,'"AppState" { "appid" "43" "name" "Jamais joué" "LastUpdated" "1700000000" }')
        self.manifest(folder,44,'"AppState" { "appid" "44" "name" "Jamais joué" "LastPlayed" "0" }')
        self.manifest(folder,45,'"AppState" { "appid" "99" "name" "Mauvais ID" "LastPlayed" "1700000000" }')
        result=details.steam_import(self.db,folder,self.rules,now=STAMP+5)
        self.assertEqual((result.found,result.inserted,result.ignored),(4,1,3))
        r=self.rows()[0]
        self.assertEqual(r[:5],('', 'Jeu "A"', STAMP, details.STEAM,details.CAT_GAME))
        self.assertEqual(details.steam_import(self.db,folder,self.rules,now=STAMP+5).inserted,0)
        with self.assertRaises(ValueError): details.steam_import(self.db,folder,Rules.parse('app:steam.exe'),now=STAMP+5)

    def test_manifest_malformed_or_ambiguous(self):
        for raw in ('"AppState" { "name" "A"','"AppState" { "appid" "1" "AppID" "2" }','"AppState" { "appid" }','"AppState" { } trailing'):
            with self.assertRaises(ValueError): details.parse_manifest(raw)

    def test_vlc_reference_unknown_date_and_exclusions(self):
        items=['file:///C:/Films/Mon%20film%2C%20partie%201.mkv','D:/Videos/autre.mp4','file://server/share/video.mp4','https://example.test/live','C:/Prive/a.mp4','file:///C:/Films/Mon%20film%2C%20partie%201.mkv']
        r=details.vlc_import_values(self.db,items,Rules.parse('dossier:C:\\Prive'))
        self.assertEqual((r.found,r.inserted,r.ignored),(6,2,3))
        self.assertEqual(self.rows()[0][:6],('C:\\Films\\Mon film, partie 1.mkv','Mon film, partie 1.mkv',0,details.VLC,details.CAT_MEDIA,sources.REL_LOW))
        self.assertEqual(details.vlc_import_values(self.db,items,Rules.parse('app:vlc.exe')).inserted,0)
        self.assertEqual(len(self.rows()),2)

    def test_source_links_refused(self):
        path=self.chrome_fixture()
        other=self.root/'other'; other.mkdir()
        try: (other/'History').symlink_to(path)
        except (OSError,NotImplementedError): self.skipTest('Liens symboliques indisponibles')
        with self.assertRaises(ValueError): details.chrome_import(self.db,other/'History',self.rules,now=STAMP+5)
        self.assertEqual(self.rows(),[])

    def test_imports_use_existing_history_archive_and_backup(self):
        path=self.chrome_fixture()
        details.chrome_import(self.db,path,self.rules,now=STAMP+5)
        details.vlc_import_values(self.db,['C:/Film.mp4'],self.rules)
        filters=history.Filters(categories=(details.CAT_WEB,),scope=history.SCOPE_ALL)
        self.assertEqual(history.query_page(self.db,filters)[1],2)
        filters=history.Filters(categories=(details.CAT_MEDIA,),scope=history.SCOPE_ARCHIVE)
        self.assertEqual(history.query_page(self.db,filters)[1],1)
        with patch.object(storage,'DB_PATH',self.db):
            backup=storage.backup_to(self.root/'backup.db')
        self.assertEqual(storage.backup_info(backup),(3,0,storage.SCHEMA_VERSION))
        with connection(self.db) as con:
            self.assertEqual(con.execute('PRAGMA user_version').fetchone()[0],storage.SCHEMA_VERSION)
            self.assertEqual(con.execute('PRAGMA quick_check').fetchall(),[('ok',)])


class ProcessTests(unittest.TestCase):
    def test_localized_ram_and_sorting_no_false_importance(self):
        text='"chrome.exe","100","Console","1","1\u202f024 Ko"\n"lsass.exe","20","Services","0","512 K"\n"other.exe","30","Console","1","N/A"\n"svchost.exe","40","Services","0","2,048 K"\n'
        result=details.parse_tasklist(text,Rules())
        self.assertEqual([p.pid for p in result],[40,100,20,30])
        self.assertEqual(result[0].memory_kib,2048)
        self.assertEqual(result[0].session_id,0)
        self.assertEqual(result[1].memory_kib,1024)
        self.assertEqual(result[2].importance,'Système essentiel présumé')
        self.assertEqual(result[-1].importance,'Non déterminée')
        self.assertIsNone(result[-1].memory_kib)
        self.assertNotIn(100,[p.pid for p in details.parse_tasklist(text,Rules.parse('app:chrome.exe'))])

    def test_invalid_csv_rows_ignored(self):
        self.assertEqual(details.parse_tasklist('INFO: no tasks\n"x","bad","a","0","1 K"\n',Rules()),[])

class DetailUiTests(unittest.TestCase):
    def test_denied_import_never_picks_or_submits(self):
        from types import SimpleNamespace
        from tests import qt_stubs
        from orbit.ui import main, inspection_controller, data_controller
        window=SimpleNamespace(_collection_paused=False,_worker=object(),worker_idle=lambda: True,submit_job=Mock())
        dialog=SimpleNamespace(Yes=1,No=2,question=Mock(return_value=2))
        picker=Mock()
        with patch.object(inspection_controller,'QMessageBox',dialog),patch.object(inspection_controller,'QFileDialog',picker):
            for category in ('web','games','media'):
                main.MainWindow.import_details(window,category)
        self.assertEqual(dialog.question.call_count,3)
        picker.getOpenFileName.assert_not_called()
        picker.getExistingDirectory.assert_not_called()
        window.submit_job.assert_not_called()

    def test_imported_url_is_inert_even_if_open_selected_called(self):
        from tests import qt_stubs
        from orbit.ui import main, inspection_controller, data_controller
        item=Mock()
        item.parent.return_value=object()
        item.data.side_effect=lambda col,role: 'https://example.test/a' if col==0 else ['date','name','url',details.CAT_WEB,details.CHROME,'Moyenne','note']
        with patch.object(data_controller,'open_path') as opener:
            main.MainWindow.open_selected(object(),item)
        opener.assert_not_called()

if __name__=='__main__': unittest.main()
