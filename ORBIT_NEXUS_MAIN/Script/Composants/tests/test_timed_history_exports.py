"""One filter for history, coverage and exports; malformed dates stay unknown."""
import csv
import json
import os
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch
from orbit.collectors import sources
from orbit.core import history, explorer, storage
from orbit.core.db import connection
from orbit.ui import annex

class TimedHistoryExports(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name); self.db=self.root/'synthetic.db'
        self.day=date(2026,12,7); self.t=datetime(2026,12,7,9).timestamp()
        with patch.object(storage,'DB_PATH',self.db): storage.ensure_db()
        self.add([('before',self.t-1,'a'),('start',self.t,'a'),('excluded_source',self.t+1,'b'),('inside',self.t+2,'a'),('end',self.t+3,'a')])
    def add(self,rows):
        with connection(self.db) as c:
            c.executemany('INSERT INTO events(shortcut_path,display_name,target_path,event_time,source) VALUES(?,?,?,?,?)',[(key,key,'C:\\Synthetic\\'+key,stamp,src) for key,stamp,src in rows])
    def query(self,filters,**kwargs):
        return history.query_page(self.db,filters,today=self.day,now=self.t+10,**kwargs)
    def read_csv(self,p):
        with p.open(encoding='utf-8-sig',newline='') as f: return list(csv.reader(f,delimiter=';'))[1:]
    def test_exact_time_filter_shared_by_all_paths(self):
        f=annex.TimedFilters(source='a',start_time=self.t,end_time=self.t+3)
        self.assertIs(annex.TimedFilters,history.TimedFilters)
        rows,n,*_=self.query(f); self.assertEqual(n,2); self.assertEqual([x[3] for x in rows],['inside','start'])
        self.assertEqual(self.query(f,page=1,page_size=1)[0][0][3],'start')
        self.assertEqual(explorer.coverage(self.db,f,self.day)['records'],2)
        out=self.root/'exact.csv'; agg=self.root/'exact.json'
        self.assertEqual(history.export_filtered(self.db,out,f,self.day),2)
        self.assertEqual([r[1] for r in self.read_csv(out)],['inside','start'])
        self.assertEqual(explorer.export_aggregate(self.db,agg,f,self.day),2)
        self.assertEqual(json.loads(agg.read_text())['records'],2)
        self.assertNotIn('inside',agg.read_text())
        self.assertEqual(history.export_filtered(self.db,out,f,self.day,anonymize=True),2)
        self.assertTrue(all(not r[1] and not r[2] and not r[6] for r in self.read_csv(out)))
    def test_invalid_time_filter_fails_closed_before_publication(self):
        dest=self.root/'exact.csv'; dest.write_text('old')
        for a,b in [(0,1),(self.t,self.t),(self.t+1,self.t),(float('inf'),float('inf')),('bad',self.t),(True,self.t)]:
            f=history.TimedFilters(start_time=a,end_time=b)
            with self.assertRaises(ValueError): self.query(f)
            with self.assertRaises(ValueError): history.export_filtered(self.db,dest,f)
            self.assertEqual(dest.read_text(),'old')
    def test_malformed_dates_archived_and_not_recent(self):
        self.add([('unknown',0,'a'),('negative',-1,'a'),('invalid_text','bad','a'),('infinity',float('inf'),'a'),('outside',253402300800,'a')])
        invalid={'unknown','negative','invalid_text','infinity','outside'}
        def names(f): return {r[3] for r in self.query(f)[0]}
        self.assertEqual(names(history.Filters(period=history.UNKNOWN_DATE)),invalid)
        self.assertEqual(names(history.Filters(scope=history.SCOPE_ARCHIVE)),invalid)
        self.assertTrue(invalid.isdisjoint(names(history.Filters(scope=history.SCOPE_RECENT))))
        self.assertEqual(history.archive_recent(self.db,now=self.t+10),5)
        self.assertEqual(names(history.Filters(scope=history.SCOPE_ARCHIVE)),names(history.Filters()))
        dest=self.root/'unknown.csv'; self.assertEqual(history.export_filtered(self.db,dest,history.Filters(period=history.UNKNOWN_DATE)),5)
        self.assertTrue(all(row[0]==history.UNKNOWN_DATE for row in self.read_csv(dest)))
    def test_exceptional_future_timestamp_matches_platform_display(self):
        far=4102444801  # 2100-01-01 + 1s, exercises fallback.
        self.add([('future',far,'a')]); rows=self.query(history.Filters(period=history.UNKNOWN_DATE))[0]
        self.assertEqual(any(r[3]=='future' for r in rows),history.event_datetime(far) is None)
    def test_redirected_destinations_refused_before_any_history_read(self):
        p=self.root/'result.csv'
        with patch.object(sources,'local_non_redirected_path',return_value=False),patch.object(history,'connection') as read:
            with self.assertRaises(ValueError): history.export_filtered(self.db,p,history.Filters())
            read.assert_not_called()
        self.assertFalse(p.exists())
    def test_sidecar_alias_guard_for_all_formats(self):
        sidecar=Path(str(self.db)+'-wal')
        # Synthetic sentinel, never passed to SQLite. Mock an alias identity
        # so the test is portable to Windows without link creation rights.
        p=self.root/'result.csv'; p.write_text('old'); sidecar.write_bytes(b'protected')
        try:
            with patch.object(history.os.path,'samefile',side_effect=lambda a,b:Path(b)==sidecar):
                with self.assertRaises(ValueError): history.checked_export_destination(self.db,p,'.csv')
            self.assertEqual(sidecar.read_bytes(),b'protected'); self.assertEqual(p.read_text(),'old')
        finally: sidecar.unlink()
    def test_destination_rechecked_before_publication(self):
        p=self.root/'result.csv'; p.write_text('old'); checks=0
        real=history.checked_export_destination
        def check(*args):
            nonlocal checks; checks+=1
            if checks==2: raise ValueError('Destination modifiée')
            return real(*args)
        with patch.object(history,'checked_export_destination',side_effect=check):
            with self.assertRaises(ValueError): history.export_filtered(self.db,p,history.Filters())
        self.assertEqual(checks,2); self.assertEqual(p.read_text(),'old'); self.assertEqual(list(self.root.glob('.orbit-export-*')),[])

    def test_failed_flush_keeps_previous_csv_for_filtered_and_selection(self):
        dest=self.root/'result.csv'; dest.write_text('old')
        rid=self.query(history.Filters(),include_ids=True)[0][0][-1]
        for action in (lambda:history.export_filtered(self.db,dest,history.Filters()),lambda:annex.export_selection(self.db,dest,[rid])):
            with patch.object(history.os,'fsync',side_effect=OSError('synthetic disk error')):
                with self.assertRaises(OSError): action()
            self.assertEqual(dest.read_text(),'old')
            self.assertEqual(list(self.root.glob('.orbit-export-*'))+list(self.root.glob('.orbit-selection-*')),[])
