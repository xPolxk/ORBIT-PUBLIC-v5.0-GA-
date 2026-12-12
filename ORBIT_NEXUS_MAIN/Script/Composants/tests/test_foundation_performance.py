"""Regression checks for the narrow covering-index page optimization."""
import csv
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch
from orbit.core import history, storage
from orbit.core.db import connection

class DeepPageTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.db=Path(temp.name)/'synthetic.db'
        with patch.object(storage,'DB_PATH',self.db): storage.ensure_db()
        with connection(self.db) as c:
            c.executemany('INSERT INTO events(shortcut_path,event_time,source,display_name,manual_archived) VALUES(?,?,?,?,?)',
                ((str(i),0 if i%7==0 else 1700000000+i%9,'Synthetic',f'File {i}',i%3==0) for i in range(83)))

    def test_deep_pages_match_reference_order_and_clamping(self):
        for include_ids in (False,True):
            with connection(self.db,readonly=True) as c:
                reference=c.execute('SELECT '+history.COLUMNS+(', id' if include_ids else '')+' FROM events ORDER BY event_time DESC,id DESC').fetchall()
            before=self.db.read_bytes()
            for size in (1,7,17,100):
                for requested in (-1,0,1,3,200):
                    rows,count,page,total,_=history.query_page(self.db,history.Filters(),requested,size,include_ids=include_ids)
                    expected_page=max(0,min(requested,(len(reference)-1)//size))
                    self.assertEqual((rows,count,page,total),(reference[expected_page*size:(expected_page+1)*size],83,expected_page,83))
            self.assertEqual(self.db.read_bytes(),before)

    def test_filtered_page_and_empty_results(self):
        for filters in (history.Filters(term='File 1'),history.Filters(scope=history.SCOPE_ARCHIVE),history.Filters(period=history.UNKNOWN_DATE),history.Filters(term='absent')):
            clause,params=history.where(filters,date(2026,12,7),1700000000)
            with connection(self.db,readonly=True) as c:
                history.setup_search(c)
                reference=c.execute('SELECT '+history.COLUMNS+' FROM events'+clause+' ORDER BY event_time DESC,id DESC',params).fetchall()
            for requested in (0,1,100):
                rows,count,page,total,_=history.query_page(self.db,filters,requested,3,date(2026,12,7),now=1700000000)
                self.assertEqual(count,len(reference)); self.assertEqual(total,83)
                self.assertEqual(page,max(0,min(requested,(len(reference)-1)//3)))
                self.assertEqual(rows,reference[page*3:(page+1)*3])

    def test_csv_date_format_and_unknown_preserved(self):
        path=self.db.with_suffix('.csv')
        self.assertEqual(history.export_filtered(self.db,path,history.Filters()),83)
        with path.open(encoding='utf-8-sig',newline='') as f: exported=list(csv.reader(f,delimiter=';'))[1:]
        with connection(self.db,readonly=True) as c:
            stamps=c.execute('SELECT event_time FROM events ORDER BY event_time DESC,id DESC').fetchall()
        expected=[dt.strftime('%Y-%m-%d %H:%M:%S') if (dt:=history.event_datetime(t)) else history.UNKNOWN_DATE for t, in stamps]
        self.assertEqual([row[0] for row in exported],expected)

    def test_deep_page_cancellable(self):
        calls=0
        def cancelled():
            nonlocal calls
            calls+=1
            return calls>=2
        with self.assertRaises(history.QueryCancelled): history.query_page(self.db,history.Filters(),page=20,page_size=1,cancelled=cancelled)
        with connection(self.db,readonly=True) as c: self.assertEqual(c.execute('PRAGMA quick_check').fetchone(),('ok',))
