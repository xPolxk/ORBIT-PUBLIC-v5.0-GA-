"""Path investigation: reference counts, not assertions about file identity."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from orbit.collectors import details, live, sources
from orbit.core import storage, trace_paths
from orbit.core.db import connection
from orbit.ui import annex


class InvestigationTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.db=Path(tmp.name)/'synthetic.db'; storage.migrate_db(self.db)
        self.path=r'D:\Projet\a.pdf'

    def insert(self, rows):
        with connection(self.db) as con:
            con.executemany('INSERT INTO events(shortcut_path,target_path,event_time,source,category) VALUES(?,?,?,?,?)',
                [(str(i),*row) for i,row in enumerate(rows)])

    def test_summary_exact_scope_and_date_bounds(self):
        self.insert([(self.path,10,live.SOURCE,live.APP),(self.path,20,live.SOURCE,live.APP),
                     (self.path,0,details.VLC,details.CAT_MEDIA),(self.path,1e30,'unknown',None),
                     (self.path,40,details.CHROME,details.CAT_WEB),(self.path.lower(),50,live.SOURCE,live.APP),
                     (r'C:\Projet\a.pdf',60,live.SOURCE,live.APP)])
        report=trace_paths.path_history_summary(self.db,self.path,limit=1)
        self.assertEqual((report['total'],report['dated'],report['unknown']),(4,2,2))
        self.assertEqual(report['sources'],(('live',2,2,10,20),('other',1,0,None,None),('vlc',1,0,None,None)))
        self.assertEqual(len(report['rows']),1); self.assertEqual(report['rows'][0][1],20); self.assertTrue(report['limited'])
        rows=trace_paths.path_history_summary(self.db,self.path,limit=4)['rows']
        self.assertEqual([row[1] for row in rows],[20,10,1e30,0])

    def test_empty_and_invalid_inputs(self):
        self.assertEqual(trace_paths.path_history_summary(self.db,self.path)['total'],0)
        for path,limit in [('relative',1),(self.path,True),(self.path,201)]:
            with self.assertRaises(ValueError):trace_paths.path_history_summary(self.db,path,limit=limit)

    def test_shared_deadline_is_not_empty_success(self):
        self.insert([(self.path,i,live.SOURCE,live.APP) for i in range(5000)])
        with patch.object(trace_paths,'PREVIEW_BUDGET_S',0):
            with self.assertRaises(TimeoutError):trace_paths.path_history_summary(self.db,self.path)
            with self.assertRaises(TimeoutError):annex.project_activity(self.db,r'D:\Projet')
        self.assertEqual(trace_paths.path_history_summary(self.db,self.path)['total'],5000)

    def test_folder_rejects_ambiguous_children_web_and_invalid_dates(self):
        self.insert([(self.path,10,live.SOURCE,live.APP),(r'd:/projet/b.pdf',1e30,'other',None),
                     (r'D:\Projet\..\Projet\c.pdf',30,'other',None),(r'D:\Projet\file.pdf:stream',40,'other',None),
                     (r'D:\Projet\A~1.pdf',50,'other',None),(r'D:\Projet\url.pdf',60,details.CHROME,details.CAT_WEB),
                     (r'D:\ProjetBis\a.pdf',70,'other',None),(r'C:\Projet\a.pdf',80,'other',None)])
        self.assertEqual(annex.project_activity(self.db,r'D:\Projet'),(2,1))
        for root in (r'D:\Projet\..',r'D:\Projet:stream',r'\\server\share'):
            with self.assertRaises(ValueError):annex.project_activity(self.db,root)

    def test_no_persistence(self):
        self.insert([(self.path,10,live.SOURCE,live.APP)])
        before=self.db.read_bytes()
        trace_paths.path_history_summary(self.db,self.path)
        annex.project_activity(self.db,r'D:\Projet')
        self.assertEqual(self.db.read_bytes(),before)

    def test_summary_reads_one_snapshot_despite_concurrent_insert(self):
        self.insert([(self.path,10,live.SOURCE,live.APP)])
        with connection(self.db) as con:
            self.assertEqual(con.execute('PRAGMA journal_mode=WAL').fetchone()[0],'wal')
        original=trace_paths._bounded_rows
        calls=[]
        def interleave(*args,**kwargs):
            value=original(*args,**kwargs); calls.append(1)
            if len(calls)==1:
                with connection(self.db) as writer:
                    writer.execute('INSERT INTO events(shortcut_path,target_path,event_time,source,category) VALUES(?,?,?,?,?)',('new',self.path,20,live.SOURCE,live.APP))
            return value
        with patch.object(trace_paths,'_bounded_rows',side_effect=interleave):
            result=trace_paths.path_history_summary(self.db,self.path)
        self.assertEqual(result['total'],1)
        self.assertEqual([r[1] for r in result['rows']],[10])
        self.assertEqual(trace_paths.path_history_summary(self.db,self.path)['total'],2)

    def test_dense_preview_keeps_latest_dated_references(self):
        self.insert([(self.path,i,live.SOURCE,live.APP) for i in range(1,5102)])
        result=trace_paths.path_history_summary(self.db,self.path,limit=3)
        self.assertEqual(result['total'],5101)
        self.assertEqual([r[1] for r in result['rows']],[5101,5100,5099])
        self.assertTrue(result['limited'])
