import tempfile
import unittest
from pathlib import Path
from datetime import datetime
from unittest.mock import patch
from orbit.collectors import system_preview as s, details
from orbit.core import storage, explorer, explorer_workspace as w, history
from orbit.core.db import connection
from orbit.core.privacy import Rules
from tests.test_system_preview import xml, API


def event(rid=1, **kwargs):
    return xml(**kwargs).replace('</System>',f'<EventRecordID>{rid}</EventRecordID></System>')


class SystemImportTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.db=Path(tmp.name)/'activity.db'; storage.migrate_db(self.db)
        self.now=datetime.fromisoformat('2026-12-08T00:00:00+00:00').timestamp()

    def prepare(self, rows, **kwargs):
        return s.prepare_local_import(Rules(),api=API(rows),now=self.now,**kwargs)

    def test_import_idempotent_and_minimal(self):
        batch=self.prepare([event(1),event(2),event(1)])
        self.assertNotIn('PRIVATE',str(batch)); self.assertEqual(len(batch.rows),3)
        a=details.commit_references(self.db,batch); b=details.commit_references(self.db,batch)
        self.assertEqual((a.found,a.inserted,a.ignored,b.inserted),(3,2,0,0))
        with connection(self.db) as c:
            rows=c.execute('SELECT shortcut_path,target_path,source,category,note FROM events').fetchall()
            self.assertEqual(len(rows),2); self.assertTrue(all(r[1]=='' and r[2]==details.SYSTEM and r[3]==details.CAT_SYSTEM for r in rows)); self.assertNotIn('PRIVATE',str(rows))

    def test_unknown_invalid_and_future_dates_refused(self):
        batch=self.prepare([xml(),event(0),event(1,stamp='2026-12-07'),event(2,stamp='2027-01-01T00:00:00Z'),event(3,provider='Other'),event(4)])
        self.assertEqual((batch.found,batch.ignored,len(batch.rows)),(6,5,1))

    def test_exclusions_prevent_any_native_query(self):
        for rules in (Rules.parse('app:secret.exe'), Rules.parse(r'dossier:C:\Secret')):
            api=API([event()])
            with self.assertRaises(ValueError): s.prepare_local_import(rules,api=api)
            self.assertEqual(api.calls,[])

    def test_cancel_no_read(self):
        api=API([event()])
        with self.assertRaises(RuntimeError): s.prepare_local_import(Rules(),api=api,cancelled=lambda:True)
        self.assertEqual(api.calls,[])

    def test_bound_and_native_failure_no_partial_batch(self):
        batch=self.prepare([event(1),event(2)],limit=1)
        self.assertTrue(batch.limited); self.assertEqual(batch.found,1)
        with self.assertRaises(OSError): self.prepare([event(1),OSError('private')])
        with connection(self.db) as c: self.assertEqual(c.execute('SELECT count(*) FROM events').fetchone()[0],0)

    def test_source_search_and_archive_semantics(self):
        details.commit_references(self.db,self.prepare([event()]))
        report=explorer.coverage(self.db,history.Filters(source=details.SYSTEM))
        self.assertEqual(report['records'],1); self.assertEqual(report['sources'][0]['source_id'],'system'); self.assertEqual(report['sources'][0]['evidence']['D'],1)
        archive=self.db.with_name('archive.db'); self.assertEqual(w.create_snapshot(self.db,archive),(1,0))
        with connection(archive) as c:
            self.assertEqual(c.execute(f'SELECT source_id,evidence_class,timestamp_kind FROM {w.VIEW}').fetchone(),('system','D','journalisation_systeme'))
            c.execute('DELETE FROM events'); self.assertEqual(c.execute(f'SELECT count(*) FROM {w.VIEW}').fetchone()[0],0)

    def test_write_failure_rolls_back(self):
        batch=self.prepare([event(1),event(2)])
        with connection(self.db) as c: c.execute("CREATE TRIGGER reject_system BEFORE INSERT ON events WHEN NEW.shortcut_path='"+batch.rows[1][0]+"' BEGIN SELECT RAISE(ABORT,'test'); END")
        import sqlite3
        with self.assertRaises(sqlite3.IntegrityError): details.commit_references(self.db,batch)
        with connection(self.db) as c: self.assertEqual(c.execute('SELECT count(*) FROM events').fetchone()[0],0)
