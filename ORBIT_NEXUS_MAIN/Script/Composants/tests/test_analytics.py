import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
from orbit.core import analytics, storage
from orbit.core.db import connection
from orbit.core.usage import Usage
from orbit.collectors import sources


class AnalyticsTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db=Path(tmp.name)/'activity.db'
        for k,v in {'DATA_DIR':self.db.parent,'DB_PATH':self.db}.items():
            p=patch.object(storage,k,v); p.start(); self.addCleanup(p.stop)
        storage.ensure_db()
        self.day=date(2026,12,6)
        self.start,self.end=analytics.day_bounds(self.day)

    def record(self, a, b, app='chrome.exe', session='test'):
        analytics.record_interval(self.db,session,app,self.start+a,self.start+b)

    def rows(self):
        with connection(self.db) as con:
            return con.execute('SELECT app,start,end FROM usage_spans ORDER BY id').fetchall()

    def test_empty_database(self):
        self.assertEqual(analytics.summary(self.db,self.start,self.end),dict(traces=0,categories=[],apps=[],seconds=0))
        self.assertEqual(analytics.day_counts(self.db,self.day,self.day),{})
        self.assertEqual(analytics.hour_counts(self.db,self.day),[0]*24)
        self.assertEqual(analytics.day_timeline(self.db,self.day)[2:],([],False))

    def test_contiguous_intervals_merge(self):
        self.record(0,1); self.record(1,2)
        self.assertEqual(self.rows(),[('chrome.exe',self.start,self.start+2)])

    def test_gaps_and_app_or_session_switch_do_not_merge(self):
        self.record(0,1); self.record(2,3); self.record(3,4,'steam.exe'); self.record(4,5,'steam.exe','other')
        self.assertEqual(len(self.rows()),4)

    def test_merge_is_bounded(self):
        for i in range(301): self.record(i,i+1)
        self.assertEqual(len(self.rows()),2)
        self.assertEqual(analytics.summary(self.db,self.start,self.end)['seconds'],301)

    def test_invalid_intervals_rejected(self):
        for a,b in [(0,0),(1,0),(0,3),(0,float('inf'))]:
            with self.assertRaises(ValueError): self.record(a,b)
        self.assertFalse(self.rows())

    def test_summary_clips_at_both_boundaries(self):
        self.record(-1,1); self.record(2,3,'steam.exe'); self.record(self.end-self.start-1,self.end-self.start+1)
        result=analytics.summary(self.db,self.start,self.end)
        self.assertEqual(result['seconds'],3)
        self.assertEqual(result['apps'],[('chrome.exe',2),('steam.exe',1)])
        self.assertEqual(result['traces'],0)

    def test_timeline_clips_and_truncates(self):
        self.record(-1,1); self.record(2,3); self.record(4,5)
        _,_,rows,truncated=analytics.day_timeline(self.db,self.day,limit=2)
        self.assertTrue(truncated)
        self.assertEqual(rows[0],('chrome.exe',self.start,self.start+1))
        self.assertEqual(len(rows),2)

    def test_zoom_range(self):
        a,b,_,_=analytics.day_timeline(self.db,self.day,quarter=2)
        analytics.record_interval(self.db,'test','steam.exe',a-1,a+1)
        analytics.record_interval(self.db,'test','steam.exe',b-1,b+1)
        self.assertEqual(analytics.day_timeline(self.db,self.day,quarter=2)[2],[('steam.exe',a,a+1),('steam.exe',b-1,b)])
        with self.assertRaises(ValueError): analytics.day_timeline(self.db,self.day,quarter=5)

    def test_calendar_ignores_unknown_and_exclusive_end(self):
        with connection(self.db) as con:
            for i,t in enumerate([0,self.start,self.start+1,self.end]):
                con.execute(sources._INSERT_SQL,(str(i),'C:\\file',str(i),t,sources.SRC_RECENT_LNK,sources.REL_MEDIUM,sources.CAT_FILE_OPENED,''))
        self.assertEqual(analytics.day_counts(self.db,self.day,self.day),{self.day.isoformat():2})
        self.assertEqual(sum(analytics.hour_counts(self.db,self.day)),2)
        self.assertEqual(analytics.summary(self.db,self.start,self.end)['traces'],2)
        self.assertEqual(analytics.summary(self.db,self.start,self.end)['seconds'],0)

    def test_periods(self):
        for p,n in [('Jour',1),('7 jours',7),('30 jours',30),('365 jours',365)]:
            self.assertEqual(analytics.period_bounds(self.day,p),(analytics.day_bounds(self.day-timedelta(days=n-1))[0],self.end))

    def test_persistence_and_backup(self):
        self.record(0,1); storage.ensure_db()
        backup=self.db.parent/'backup.db'; storage.backup_to(backup)
        self.assertEqual(analytics.summary(backup,self.start,self.end)['seconds'],1)
        self.assertEqual(len(self.rows()),1)

    def test_usage_sink_rejects_clock_jump_pause_and_app_switch(self):
        u=Usage(sink=lambda session,name,a,b: analytics.record_interval(self.db,session,name,a,b))
        a=SimpleNamespace(executable=r'C:\\chrome.exe'); b=SimpleNamespace(executable=r'C:\\steam.exe')
        u.sample(a,0,self.start); u.sample(a,1,self.start+1)
        u.sample(a,2,self.start+100); u.sample(b,3,self.start+101)
        u.sample(b,4,self.start+102); u.interrupt(); u.sample(b,5,self.start+103)
        self.assertEqual(analytics.summary(self.db,self.start,self.end)['seconds'],2)


if __name__=='__main__': unittest.main()
