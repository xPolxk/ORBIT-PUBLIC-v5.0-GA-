"""Read-only investigation must not silently return an incomplete result."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from orbit.core import storage,trace_paths
from orbit.core.db import connection
from orbit.collectors import details,live

class PathBudgetTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.db=Path(tmp.name)/'synthetic.db'; storage.migrate_db(self.db)

    def test_exact_path_ignores_web_but_keeps_unknown_category(self):
        path=r'D:\file.pdf'
        with connection(self.db) as con:
            con.executemany('INSERT INTO events(shortcut_path,target_path,event_time,source,category) VALUES(?,?,?,?,?)',[
                ('one',path,10,live.SOURCE,None),('two',path,20,live.SOURCE,details.CAT_WEB)])
        rows,more=trace_paths.recorded_rows(self.db,path=path)
        self.assertEqual(len(rows),1); self.assertEqual(rows[0][1],10); self.assertFalse(more)

    def test_sql_deadline_for_both_queries_never_returns_empty_success(self):
        with connection(self.db) as con:
            con.executemany('INSERT INTO events(shortcut_path,target_path,event_time,source) VALUES(?,?,?,?)',
                ((str(i),r'D:\other.pdf',i,live.SOURCE) for i in range(5000)))
        for query in (lambda:trace_paths.recorded_rows(self.db,path=r'D:\missing.pdf'),
                      lambda:trace_paths.basename_rows(self.db,r'D:\missing.pdf')):
            with self.subTest(query=query),patch.object(trace_paths,'PREVIEW_BUDGET_S',0):
                with self.assertRaises(TimeoutError): query()
        rows,more=trace_paths.recorded_rows(self.db,path=r'D:\other.pdf',limit=2)
        self.assertEqual(len(rows),2); self.assertTrue(more)
