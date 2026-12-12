"""Phase 2 integration: real SQLite, production worker lanes, simulated Qt clock.
Only disposable fixtures; no browser/profile access or network.
"""
from contextlib import closing
import hashlib
import logging
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch, Mock

from tests import qt_stubs
from tests import test_chrome_sync
from orbit.collectors import details, sources
from orbit.core import chrome_sync as sync, history, storage
from orbit.core.db import connection
from orbit.core.privacy import Rules
from orbit.core.worker import ReadOnlyWorker, SerialWorker
from orbit.ui import main
from scripts import validate_copy


class AutomaticPhase2(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name); self.db=self.root/'orbit.db'
        self.source=self.root/'Google'/'Chrome'/'User Data'/'Default'/'History'
        self.source.parent.mkdir(parents=True)
        storage.migrate_db(self.db)
        self.browser=sqlite3.connect(self.source)
        self.addCleanup(self.browser.close)
        self.browser.execute('PRAGMA journal_mode=WAL')
        self.browser.execute('PRAGMA wal_autocheckpoint=0')
        self.browser.executescript('CREATE TABLE urls(id INTEGER PRIMARY KEY,url TEXT,title TEXT); CREATE TABLE visits(id INTEGER PRIMARY KEY,url INTEGER,visit_time INTEGER,transition INTEGER);')
        self.now=time.time()-60
        self.tick=1000.0
        for p in (patch.dict(os.environ,{'LOCALAPPDATA':str(self.root)}),patch.object(storage,'DB_PATH',self.db),patch.object(sources,'EXCLUSIONS',Rules())):
            p.start(); self.addCleanup(p.stop)
        self.w=test_chrome_sync.UiTests().window()
        logger=logging.Logger('phase2-fixture'); logger.addHandler(logging.NullHandler())
        self.w._worker=SerialWorker(logger=logger)
        self.w._chrome_reader=ReadOnlyWorker(logger=logger)
        self.w._chrome_request=self.w._chrome_prepared=None
        self.w.submit_job=lambda *args: main.MainWindow.submit_job(self.w,*args)
        self.addCleanup(self.shutdown)
        self.configure(sync.FULL)

    def shutdown(self):
        self.w._chrome_reader.close(3)
        deadline=time.monotonic()+3
        while self.w._worker.busy and time.monotonic()<deadline:
            self.w._worker.poll(); time.sleep(.005)
        self.w._worker.close(3)

    def configure(self,precision,mode=sync.AUTOMATIC):
        cfg=sync.Settings(mode,'Default',('excluded.test',),precision)
        sync.save(self.root,cfg)
        self.w._chrome_schedule.reset(sync.load(self.root))
        self.w._chrome_cache=details.ChromeCache()

    def visit(self,n,url=None,title=None,transition=0,commit=True):
        url=url or f'https://example.test/page/{n}?q=secret-{n}#section'
        title=title or f'Page privée {n}'
        self.browser.execute('INSERT INTO urls VALUES(?,?,?)',(n,url,title))
        self.browser.execute('INSERT INTO visits VALUES(?,?,?,?)',(n,n,details.EPOCH_US+int((self.now+n)*1e6),transition))
        if commit: self.browser.commit()
        return url,title

    def rows(self):
        with connection(self.db,readonly=True) as c:
            self.assertEqual(c.execute('PRAGMA quick_check').fetchall(),[('ok',)])
            return c.execute('SELECT target_path,display_name,event_time FROM events WHERE source=? ORDER BY event_time',(details.CHROME,)).fetchall()

    def digest(self):
        return {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in (self.source,Path(str(self.source)+'-wal')) if p.exists()}

    def start(self):
        with patch.object(main.time,'monotonic',return_value=self.tick):
            main.MainWindow.maybe_sync_chrome(self.w)

    def finish(self):
        deadline=time.monotonic()+5
        while time.monotonic()<deadline:
            main.MainWindow.process_chrome_reader(self.w)
            result=self.w._worker.poll()
            if result is not None:
                with patch.object(main.time,'monotonic',return_value=self.tick):
                    if result.error: self.w._job_error(result.error)
                    else: self.w._job_callback(result.value)
            if self.w._chrome_request is None and not self.w._worker.busy: return
            time.sleep(.005)
        self.fail('Worker timeout')

    def cycle(self,advance=60):
        self.start(); self.finish(); self.tick+=advance

    def test_automatic_open_wal_full_and_new_visits(self):
        url,title=self.visit(1); self.visit(2,'https://excluded.test/private'); self.visit(3,transition=3)
        before=self.digest(); self.cycle()
        self.assertEqual(self.digest(),before); self.assertEqual(len(self.rows()),1)
        self.assertEqual(self.rows()[0][:2],(url,title))
        self.assertAlmostEqual(self.rows()[0][2],self.now+1,places=5)
        self.cycle(); self.assertEqual(len(self.rows()),1)
        next_url,next_title=self.visit(4); before=self.digest(); self.cycle()
        self.assertEqual(self.digest(),before); self.assertEqual(len(self.rows()),2)
        self.assertEqual(self.rows()[1][:2],(next_url,next_title))
        for term in ('secret-4',next_title):
            self.assertEqual(history.query_page(self.db,history.Filters(term=term))[1],1)
        self.assertEqual(self.w.refresh_automatic.call_count,2)

    def test_precision_changes_and_restart_do_not_duplicate(self):
        self.configure(sync.DOMAIN); self.visit(1); self.cycle()
        self.configure(sync.PATH); self.visit(2); self.cycle()
        self.configure(sync.FULL); url,title=self.visit(3); self.cycle()
        expected=[('https://example.test','example.test'),('https://example.test/page/2','Page privée 2'),(url,title)]
        self.assertEqual([r[:2] for r in self.rows()],expected)
        self.w._chrome_schedule.reset(sync.load(self.root)); self.w._chrome_cache=details.ChromeCache()
        self.cycle(); self.assertEqual([r[:2] for r in self.rows()],expected)

    def test_pause_resume_and_consent_revocation_before_write(self):
        self.visit(1); self.w._collection_paused=True; self.cycle(); self.assertEqual(self.rows(),[])
        self.w._collection_paused=False; self.start()
        self.assertIsNotNone(self.w._chrome_request)
        self.configure(sync.DOMAIN,sync.MANUAL); self.finish(); self.assertEqual(self.rows(),[])
        self.cycle(); self.assertEqual(self.rows(),[])
        self.configure(sync.FULL); self.cycle(); self.assertEqual(len(self.rows()),1)

    def test_uncommitted_visit_not_imported_until_commit(self):
        self.visit(1); self.visit(2,commit=False); self.cycle(); self.assertEqual(len(self.rows()),1)
        self.browser.commit(); self.cycle(); self.assertEqual(len(self.rows()),2)

    def test_writer_failure_rolls_back_and_retries(self):
        self.visit(1)
        with patch.object(details,'_save_chrome_progress',side_effect=sqlite3.OperationalError('private-fixture')):
            self.cycle()
        self.assertEqual(self.rows(),[]); self.assertNotIn('private-fixture',self.w._chrome_last)
        self.cycle(); self.assertEqual(len(self.rows()),1)
        self.cycle(); self.assertEqual(len(self.rows()),1)

    def test_private_values_absent_from_copy_diagnostic_and_redaction(self):
        url,title=self.visit(1); self.cycle()
        work=self.root/'diagnostic'; work.mkdir(); output=[]
        validate_copy.validate(self.db,work,output.append)
        self.assertNotIn(url,'\n'.join(output)); self.assertNotIn(title,'\n'.join(output))
        self.assertEqual(storage.redact_chrome_history(self.db),1)
        self.w._chrome_cache=details.ChromeCache(); self.cycle()
        self.assertEqual([r[:2] for r in self.rows()],[('https://example.test','example.test')])
