import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from orbit.collectors import sources, live
from orbit.core import storage, history
from orbit.core.db import connection


def shell_link(target=None):
    h = bytearray(76)
    struct.pack_into('<I', h, 0, 76)
    h[4:20] = bytes.fromhex('0114020000000000c000000000000046')
    if target is None:
        return bytes(h)
    struct.pack_into('<I', h, 20, 2)
    b = target.encode('ascii') + b'\x00'
    li = bytearray(28 + len(b))
    struct.pack_into('<IIIIIII', li, 0, len(li), 28, 1, 0, 28, 0, 0)
    li[28:] = b
    return bytes(h + li)


class CollectionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / 'activity.db'
        self.recent = self.root / 'Recent'
        self.recent.mkdir()
        for name,value in {'DATA_DIR':self.root,'DB_PATH':self.db,'CONFIG_PATH':self.root/'settings.json'}.items():
            p = patch.object(storage,name,value)
            p.start(); self.addCleanup(p.stop)
        storage.ensure_db()

    def scan(self):
        with patch.object(sources,'recent_directory',return_value=self.recent), patch.object(sources,'HAS_WIN32COM',False):
            return sources.run_scan(sources.scan_recent_lnk,self.db)

    def rows(self):
        return history.query_page(self.db,history.Filters())[0]

    def test_binary_fallback_import_and_dedup(self):
        (self.recent/'rapport.lnk').write_bytes(shell_link(r'C:\Test\rapport.txt'))
        self.assertEqual(self.scan(),1)
        self.assertEqual(self.scan(),0)
        self.assertEqual(self.rows()[0][0],r'C:\Test\rapport.txt')
        self.assertEqual(self.rows()[0][3],'rapport.txt')
        self.assertEqual(self.rows()[0][5],sources.REL_LOW)

    def test_unresolved_kept_and_invalid_reported(self):
        (self.recent/'photo.lnk').write_bytes(shell_link())
        (self.recent/'bad.lnk').write_bytes(b'bad')
        self.assertEqual(self.scan(),1)
        report=sources.LAST_REPORTS[sources.SRC_RECENT_LNK]
        self.assertEqual((report.found,report.inserted,report.unresolved,report.errors),(2,1,1,1))
        self.assertIsNone(self.rows()[0][0])
        self.assertEqual(self.rows()[0][3],'photo')

    def test_empty_collection_report(self):
        self.assertEqual(self.scan(),0)
        self.assertIn('Aucun raccourci',sources.diagnostic_text(self.db))

    def test_live_app_browser_folder_and_group(self):
        session=live.Session()
        app=live.Observation(1,1,r'C:\Program Files\Spotify.exe')
        browser=live.Observation(2,2,r'C:\Program Files\chrome.exe')
        folder=live.Observation(3,3,r'C:\Windows\explorer.exe',r'C:\Users\Me\Documents')
        for o in (app,browser,folder):
            self.assertEqual(session.poll(self.db,o,lambda _:True,1),1)
            self.assertEqual(session.poll(self.db,o,lambda _:True,1),0)
        self.assertEqual(len(self.rows()),3)
        rows=history.query_page(self.db,history.Filters(categories=(live.APP,live.BROWSER)))[0]
        self.assertEqual({r[3] for r in rows},{'Spotify.exe','chrome.exe'})
        self.assertEqual(history.query_page(self.db,history.Filters(categories=(live.FOLDER,)))[0][0][0],folder.folder)

    def test_disappearance_is_not_process_exit(self):
        session=live.Session()
        app=live.Observation(1,1,r'C:\Spotify.exe')
        session.poll(self.db,app,lambda _:True,1)
        self.assertEqual(session.poll(self.db,None,lambda _:None,2),0)
        self.assertEqual(session.poll(self.db,None,lambda _:False,3),1)
        self.assertEqual(session.poll(self.db,None,lambda _:False,4),0)
        row=self.rows()[0]
        self.assertEqual(row[4],live.APP_GONE)
        self.assertIn('pas nécessairement',row[6])

    def test_unknown_observation_does_not_invent_event(self):
        self.assertEqual(live.Session().poll(self.db,None,lambda _:False,1),0)
        self.assertEqual(self.rows(),[])
