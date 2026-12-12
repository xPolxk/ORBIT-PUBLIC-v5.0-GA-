"""One measurement contract for stats and day reports, including coverage gaps."""
import random
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch
from collections import Counter
from orbit.core import analytics, storage, explorer_workspace as workspace, history
from orbit.core.db import connection

class MeasurementConsistency(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.db=Path(tmp.name)/'synthetic.db'
        with patch.object(storage,'DB_PATH',self.db): storage.ensure_db()
        self.day=date(2026,12,7); self.start,self.end=analytics.day_bounds(self.day)
    def add(self, rows):
        with connection(self.db) as con:
            con.executemany('INSERT INTO usage_spans(session,app,start,end) VALUES(?,?,?,?)',
                [(str(i),app,self.start+a,self.start+b) for i,(app,a,b) in enumerate(rows)])
    def screen(self):
        with connection(self.db,readonly=True) as con:
            return analytics.screen_time(con,self.day,'Jour')
    def test_summary_union_and_ambiguous_not_assigned(self):
        self.add([('a',0,10),('a',1,5),('b',5,15),('a',20,30)])
        r=self.screen(); summary=analytics.summary(self.db,self.start,self.end)
        self.assertEqual(r['seconds'],25); self.assertEqual(r['ambiguous_seconds'],5)
        self.assertEqual(summary['seconds'],25); self.assertEqual(summary['apps'],[('a',15),('b',5)])
        self.assertEqual(r['gap_count'],2); self.assertEqual(r['unmeasured_seconds'],self.end-self.start-25)
        self.assertEqual(r['largest_gap_seconds'],self.end-self.start-30)
    def test_empty_and_full_day(self):
        r=self.screen(); self.assertEqual(r['gap_count'],1); self.assertEqual(r['largest_gap_seconds'],self.end-self.start)
        self.add([('a',-3,self.end-self.start+5)])
        r=self.screen(); self.assertEqual(r['gap_count'],0); self.assertEqual(r['unmeasured_seconds'],0); self.assertEqual(r['largest_gap_seconds'],0)
        self.assertEqual(r['seconds'],self.end-self.start)
    def test_random_integer_oracle(self):
        rng=random.Random(741); rows=[]; active=[set() for _ in range(120)]
        for _ in range(100):
            a=rng.randrange(-10,120); b=a+rng.randrange(1,12); app=rng.choice(['a','b','c']); rows.append((app,a,b))
            for i in range(max(a,0),min(b,len(active))): active[i].add(app)
        self.add(rows)
        # Clip to a non-calendar interval, including both boundaries.
        with connection(self.db,readonly=True) as con:
            r=analytics._measure(con,[self.start,self.start+120],[self.start,self.start+120],[''],lambda:False)
        seconds=sum(bool(v) for v in active); conflict=sum(len(v)>1 for v in active)
        exact=Counter(next(iter(v)) for v in active if len(v)==1)
        gaps=[]; length=0
        for v in [*active,{'end'}]:
            if not v: length+=1
            elif length: gaps.append(length); length=0
        self.assertEqual(r['seconds'],seconds); self.assertEqual(r['ambiguous_seconds'],conflict)
        self.assertEqual({a:s for a,s,_ in r['apps']},exact)
        self.assertEqual((r['unmeasured_seconds'],r['gap_count'],r['largest_gap_seconds']),(sum(gaps),len(gaps),max(gaps,default=0)))
    def test_day_comparison_and_legacy_view_share_calculation(self):
        self.add([('a',0,10),('b',5,15)])
        before=self.db.read_bytes()
        r=workspace.day_report(self.db,self.day)
        self.assertEqual(r['measured_seconds'],15); self.assertEqual(r['unmeasured_seconds'],self.end-self.start-15)
        self.assertIn('Sans mesure',workspace.day_text(r)); self.assertIn('heures futures',workspace.day_text(r))
        d=workspace.compare_days(self.db,date(2026,12,6),self.day)
        self.assertEqual(d['second']['gap_count'],1); self.assertIn('Sans mesure',workspace.comparison_text(d))
        view=analytics.query_view(analytics.ViewRequest(self.db,'stats',self.day,screen=True))
        self.assertEqual(view['summary']['seconds'],view['screen']['seconds']); self.assertEqual(self.db.read_bytes(),before)
    def test_no_extra_measurement_scan_in_screen_view(self):
        self.add([('a',0,1)])
        with patch.object(analytics,'_measure',wraps=analytics._measure) as measure:
            analytics.query_view(analytics.ViewRequest(self.db,'stats',self.day,screen=True))
        self.assertEqual(measure.call_count,2)
    def test_cancel_empty_and_bad_values(self):
        with connection(self.db) as con:
            with self.assertRaises(history.QueryCancelled): analytics.screen_time(con,self.day,'Jour',lambda:True)
            con.execute('INSERT INTO usage_spans(session,app,start,end) VALUES(?,?,?,?)',('bad','a',self.start,'not-a-time'))
        self.assertEqual(self.screen()['seconds'],0)
