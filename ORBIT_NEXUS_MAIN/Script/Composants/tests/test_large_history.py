"""Independent legacy SQL oracle for literal search and bidirectional pages."""
import random
import tempfile
import threading
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch
from orbit.core import history, storage
from orbit.core.db import connection

LEGACY = "instr(fold(COALESCE(target_path,'') || ' ' || COALESCE(display_name,'') || ' ' || COALESCE(category,'') || ' ' || COALESCE(source,'') || ' ' || COALESCE(reliability,'') || ' ' || COALESCE(note,'')), ?) > 0"

class LargeHistoryTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.db=Path(tmp.name)/'synthetic.db'; self.now=1796626800
        self.today=date(2026,12,7)
        with patch.object(storage,'DB_PATH',self.db): storage.ensure_db()
        rng=random.Random(3012)
        names=['Straße','ÉTÉ_%','İstanbul','Σςσ','a\x00b',None,'common','common']
        with connection(self.db) as c:
            c.executemany('INSERT INTO events(shortcut_path,target_path,display_name,event_time,source,reliability,category,note,manual_archived) VALUES(?,?,?,?,?,?,?,?,?)',
                [(str(i),'C:\\fake' if i%2 else None,names[i%len(names)],0 if i%9==0 else self.now-rng.randrange(1,15000), 'Jump List (historique)' if i%5==0 else 'Synthétique',None,'A' if i%2 else 'B','literal cross' if i%3==0 else None,i%7==0) for i in range(633)])
            # Equal dates, including unknown dates; no assumed insertion chronology.
            c.execute('UPDATE events SET event_time=? WHERE id%11=0',(self.now-10,))

    def reference(self, f):
        from dataclasses import replace
        clause,params=history.where(replace(f,term=''),self.today,self.now)
        if f.term.strip():
            clause+=(' AND ' if clause else ' WHERE ')+LEGACY
            params.append(f.term.strip().casefold())
        with connection(self.db,readonly=True) as c:
            history.setup_search(c)
            c.create_function('fold',1,lambda v:str(v or '').casefold())
            return c.execute('SELECT '+history.COLUMNS+',id FROM events'+clause+' ORDER BY event_time DESC,id DESC',params).fetchall()

    def compare_pages(self,f,size=17):
        reference=self.reference(f)
        for page in (-1,0,1,3,len(reference)//size//2,max(0,(len(reference)-1)//size-1),99999):
            expected=max(0,min(page,max(0,(len(reference)-1)//size)))
            result=history.query_page(self.db,f,page,size,self.today,now=self.now,include_ids=True)
            self.assertEqual(result[:4],(reference[expected*size:(expected+1)*size],len(reference),expected,633))

    def test_reverse_partial_and_equal_dates(self):
        for size in (1,17,200,633,700): self.compare_pages(history.Filters(),size)

    def test_filtered_bidirectional(self):
        for f in (history.Filters(scope=history.SCOPE_ARCHIVE),history.Filters(scope=history.SCOPE_RECENT),history.Filters(period=history.UNKNOWN_DATE),history.Filters(category='A'),history.Filters(source='Jump List'),history.Filters(categories=('A','B'),scope=history.SCOPE_ARCHIVE)):
            self.compare_pages(f)

    def test_literal_legacy_equivalence(self):
        for term in ('STRASSE','été_%','i\u0307stanbul','σσσ','a\x00b','literal cross','fake common','  common  ','%', '_',"' OR 1=1 --",'absent',' '):
            for cap in (2,4096):
                with patch.object(history,'RARE_MATCH_CAP',cap): self.compare_pages(history.Filters(term=term))

    def test_common_with_all_filters(self):
        with patch.object(history,'RARE_MATCH_CAP',2):
            self.compare_pages(history.Filters(term='common',category='A',scope=history.SCOPE_RECENT),3)
            self.compare_pages(history.Filters(term='synthétique',scope=history.SCOPE_ARCHIVE),10)

    def test_export_matches_legacy_reference(self):
        import csv
        f=history.Filters(term='ÉTÉ_%'); reference=self.reference(f)
        path=self.db.parent/'result.csv'
        self.assertEqual(history.export_filtered(self.db,path,f,self.today,now=self.now),len(reference))
        with path.open(encoding='utf-8-sig',newline='') as stream:
            rows=list(csv.reader(stream,delimiter=';'))[1:]
        self.assertEqual([r[2] for r in rows],[r[0] or '' for r in reference])

    def test_cancel_during_search_no_changes(self):
        before=self.db.read_bytes(); calls=0
        def cancelled():
            nonlocal calls
            calls+=1
            return calls>2
        with self.assertRaises(history.QueryCancelled):
            history.query_page(self.db,history.Filters(term='absent'),cancelled=cancelled)
        self.assertEqual(before,self.db.read_bytes())

    def test_wal_reverse_page_uses_same_snapshot(self):
        with connection(self.db) as c: c.execute('PRAGMA journal_mode=WAL')
        f=history.Filters(); expected=self.reference(f)[-3:]
        old_setup=history.setup_search; inserted=threading.Event()
        def setup(c):
            old_setup(c)
            def trace(sql):
                if 'SELECT COUNT(*) FROM events WHERE event_time' in sql and not inserted.is_set():
                    # Snapshot was established by total count, before this callback.
                    with connection(self.db,existing=True) as writer:
                        writer.execute('INSERT INTO events(shortcut_path,event_time,source) VALUES(?,?,?)',('new',0,'new'))
                    inserted.set()
            c.set_trace_callback(trace)
        with patch.object(history,'setup_search',setup):
            result=history.query_page(self.db,f,99999,10,self.today,now=self.now,include_ids=True)
        self.assertTrue(inserted.is_set())
        self.assertEqual(result[:4],(expected,633,63,633))
        self.assertEqual(len(self.reference(f)),634)
