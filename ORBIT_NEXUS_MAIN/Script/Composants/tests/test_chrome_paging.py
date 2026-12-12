import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from orbit.collectors import details
from orbit.core import storage, chrome_sync
from orbit.core.db import connection
from orbit.core.privacy import Rules


class ChromePages(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.root=Path(tmp.name)
        self.db=self.root/'activity.db'; self.source=self.root/'History'
        with patch.object(storage,'DB_PATH',self.db): storage.ensure_db()
        self.raw=details.EPOCH_US+1700000000*1000000; self.cache=details.ChromeCache()
        with connection(self.source) as con:
            con.execute('CREATE TABLE urls(id INTEGER PRIMARY KEY,url TEXT)')
            con.execute('CREATE TABLE visits(id INTEGER PRIMARY KEY,url INTEGER,visit_time INTEGER,transition INTEGER)')
            con.execute("INSERT INTO urls VALUES(1,'https://example.test/synthetic')")
            con.executemany('INSERT INTO visits VALUES(?,1,?,0)',[(i,self.raw) for i in range(1,8)])
    def prepare(self,**kwargs): return details.prepare_chrome(self.db,self.source,Rules(),limit=3,cache=self.cache,**kwargs)
    def commit(self,p,**kwargs): return details.commit_chrome(self.db,p,limit=3,cache=self.cache,now=1700000010,**kwargs)
    def cycle(self,**kwargs): return self.commit(self.prepare(**kwargs),**kwargs)
    def count(self):
        with connection(self.db,readonly=True) as con: return con.execute('SELECT COUNT(*) FROM events').fetchone()[0]
    def test_equal_timestamps_all_pages_and_cache(self):
        results=[self.cycle() for _ in range(3)]
        self.assertEqual([r.inserted for r in results],[3,3,1]); self.assertEqual([r.limited for r in results],[True,True,False]); self.assertEqual(self.count(),7)
        self.assertTrue(self.prepare().unchanged)
    def test_cursor_advance_only_after_commit(self):
        p=self.prepare(); self.assertIsNone(self.cache.before)
        with patch.object(details,'_chrome_write',side_effect=OSError):
            with self.assertRaises(OSError): self.commit(p)
        self.assertIsNone(self.cache.before); self.assertEqual(self.prepare().batch,p.batch)
        self.commit(p); self.assertEqual(self.cache.before,(self.raw,5))
    def test_new_visits_during_backfill_revisit_newest(self):
        self.cycle()
        with connection(self.source) as c: c.execute('INSERT INTO visits VALUES(8,1,?,0)',(self.raw+1000000,))
        self.cycle(); self.assertTrue(self.cycle().limited); self.assertEqual(self.count(),8)
        self.cycle(); self.assertEqual(self.count(),8)
    def test_scope_change_restarts(self):
        self.cycle(); self.assertIsNotNone(self.cache.before)
        p=self.prepare(domains=('other.test',)); self.assertIsNone(p.before)
    def test_clear_policy_works_across_pages(self):
        self.cycle(); storage.clear_activity(self.db,now=1700000001)
        self.cycle(); self.cycle(); self.assertEqual(self.count(),0)
    def test_manual_single_page_still_explicitly_limited(self):
        result=details.chrome_import(self.db,self.source,Rules(),limit=3,now=1700000010)
        self.assertTrue(result.limited); self.assertEqual(self.count(),3)
    def test_startup_continues_pages_without_live_journal(self):
        s=chrome_sync.Schedule(chrome_sync.Settings(chrome_sync.STARTUP,'Default'))
        s.accepted(0); s.finished(1); s.more_pages(1)
        self.assertFalse(s.due(60,live=False)); self.assertTrue(s.due(61,live=False))
        s.accepted(61); s.finished(62); self.assertFalse(s.due(200,live=False))

    def test_restart_resumes_persisted_cursor(self):
        self.cycle(); self.cache=details.ChromeCache()
        p=self.prepare(); self.assertEqual(p.before,(self.raw,5)); self.assertEqual(self.commit(p).inserted,3)
        self.cache=details.ChromeCache(); self.assertEqual(self.cycle().inserted,1)
        self.assertEqual(self.count(),7)
        with connection(self.db,readonly=True) as c: self.assertEqual(c.execute('SELECT COUNT(*) FROM orbit_chrome_progress').fetchone()[0],0)
    def test_cursor_and_rows_roll_back_together(self):
        p=self.prepare()
        with patch.object(details,'_save_chrome_progress',side_effect=OSError('synthetic failure')):
            with self.assertRaises(OSError): self.commit(p)
        self.assertEqual(self.count(),0); self.assertIsNone(self.cache.before)
        self.cache=details.ChromeCache(); self.assertIsNone(self.prepare().before)
    def test_previous_cursor_preserved_on_second_page_failure(self):
        self.cycle(); p=self.prepare()
        with patch.object(details,'_save_chrome_progress',side_effect=OSError):
            with self.assertRaises(OSError): self.commit(p)
        self.assertEqual(self.count(),3); self.cache=details.ChromeCache(); self.assertEqual(self.prepare().before,(self.raw,5))
    def test_clear_removes_progress_and_prevents_reimport(self):
        self.cycle(); storage.clear_activity(self.db,now=1700000001); self.cache=details.ChromeCache()
        self.assertIsNone(self.prepare().before); self.assertEqual(self.cycle().inserted,0)
    def test_backup_and_validator_preserve_progress(self):
        from scripts.validate_copy import snapshot, validate
        self.cycle(); before=snapshot(self.db)
        self.assertIn('orbit_chrome_progress',before['policy'])
        with patch.object(storage,'DB_PATH',self.db): backup=storage.backup_to(self.root/'backup.db')
        self.assertEqual(snapshot(backup),before)
        work=self.root/'validation'; work.mkdir(); copy=validate(backup,work,emit=lambda _:None)
        self.assertEqual(snapshot(copy),before)
        # Different database path cannot inherit the original source scope.
        cache=details.ChromeCache()
        p=details.prepare_chrome(copy,self.source,Rules(),limit=3,cache=cache)
        self.assertIsNone(p.before)
    def test_reset_source_inode_restarts(self):
        self.cycle()
        renamed=self.source.with_name('old-History'); self.source.rename(renamed)
        with connection(self.source) as c:
            c.execute('CREATE TABLE urls(id INTEGER PRIMARY KEY,url TEXT)')
            c.execute('CREATE TABLE visits(id INTEGER PRIMARY KEY,url INTEGER,visit_time INTEGER,transition INTEGER)')
            c.execute("INSERT INTO urls VALUES(1,'https://other.test/')")
            c.execute('INSERT INTO visits VALUES(1,1,?,0)',(self.raw+1000000,))
        self.cache=details.ChromeCache(); self.assertIsNone(self.prepare().before)
        self.assertEqual(self.cycle().inserted,1)
