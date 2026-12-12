import tempfile
import unittest
from pathlib import Path
from datetime import date
from unittest.mock import patch
from orbit.collectors import explorer_preview as p, details
from orbit.core import storage, explorer, history, explorer_workspace as w
from orbit.core.db import connection
from orbit.core.privacy import Rules
from tests import test_explorer_beta


class BrowserImportTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name); self.db=self.root/'activity.db'; storage.migrate_db(self.db)
    def fixture(self,browser):
        return test_explorer_beta.PreviewTests.browser(self,browser)
    def test_persistent_import_both_sources_and_provenance(self):
        for browser,source,sid in [('Edge',details.EDGE,'edge'),('Firefox',details.FIREFOX,'firefox')]:
            path=self.fixture(browser); original=path.read_bytes()
            batch=p.prepare_browser_import(path,browser,Rules(),domains=('excluded.com',))
            self.assertEqual((batch.found,batch.ignored,len(batch.rows)),(3,2,1))
            self.assertNotIn('PRIVATE',str(batch)); self.assertNotIn(str(path),str(batch))
            self.assertEqual(batch.rows[0][1],'https://example.com')
            self.assertEqual(details.commit_references(self.db,batch).inserted,1)
            self.assertEqual(details.commit_references(self.db,batch).inserted,0)
            self.assertEqual(path.read_bytes(),original)
            result=explorer.coverage(self.db,history.Filters(source=source))
            self.assertEqual(result['sources'][0]['evidence']['D'],1); self.assertEqual(result['sources'][0]['source_id'],sid)
        archive=self.root/'archive.db'; self.assertEqual(w.create_snapshot(self.db,archive),(2,0))
        with connection(archive) as c:
            self.assertEqual(c.execute(f'SELECT source_id,evidence_class,timestamp_kind FROM {w.VIEW} ORDER BY legacy_id').fetchall(),[('edge','D','visite_declaree'),('firefox','D','visite_declaree')])
    def test_excluded_folder_and_app_refused(self):
        path=self.fixture('Edge')
        for rules in [Rules.parse('app:msedge.exe'),Rules.parse(r'dossier:C:\Private')]:
            with self.assertRaises(ValueError): p.prepare_browser_import(path,'Edge',rules)
    def test_limit_future_and_sidecars(self):
        path=self.fixture('Firefox'); b=p.prepare_browser_import(path,'Firefox',Rules(),limit=1,now=1)
        self.assertTrue(b.limited); self.assertEqual((b.found,b.ignored,len(b.rows)),(1,1,0))
        Path(str(path)+'-wal').write_bytes(b'test')
        with self.assertRaises(ValueError): p.prepare_browser_import(path,'Firefox',Rules())
    def test_changed_copy_rejected(self):
        path=self.fixture('Edge'); original=details._signature(path)
        with patch.object(details,'_signature',side_effect=[original,(0,0,0)]):
            with self.assertRaises(ValueError): p.prepare_browser_import(path,'Edge',Rules())
    def test_readonly_and_locked_database_error_no_write(self):
        path=self.fixture('Firefox')
        import sqlite3
        with patch.object(p.sqlite3,'connect',side_effect=sqlite3.OperationalError('private')):
            with self.assertRaises(sqlite3.OperationalError): p.prepare_browser_import(path,'Firefox',Rules())
        with connection(self.db) as c: self.assertEqual(c.execute('SELECT count(*) FROM events').fetchone()[0],0)
    def test_global_clear_blocks_reimport_for_both_browsers(self):
        batches=[p.prepare_browser_import(self.fixture(browser),browser,Rules()) for browser in ('Edge','Firefox')]
        for batch in batches: self.assertEqual(details.commit_references(self.db,batch).inserted,2)
        storage.clear_activity(self.db,now=1700000001)
        storage.clear_activity(self.db,now=1)  # backward clock must not weaken barriers
        for batch in batches:
            result=details.commit_references(self.db,batch)
            self.assertEqual((result.inserted,result.ignored),(0,batch.found))
        with connection(self.db) as c: self.assertEqual(c.execute('SELECT count(*) FROM events').fetchone()[0],0)
