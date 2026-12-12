import tempfile
import unittest
from datetime import date
from pathlib import Path
from orbit.core import analytics as a, storage
from orbit.core.db import connection
from orbit.collectors import details,live
from orbit.core.history import QueryCancelled

class TracksTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.db=Path(tmp.name)/'db'; storage.migrate_db(self.db); self.day=date(2026,12,7); self.start,self.end=a.day_bounds(self.day)
        with connection(self.db) as c:
            for i,src,cat,stamp in [(1,details.EDGE,details.CAT_WEB,self.start),(2,details.SYSTEM,details.CAT_SYSTEM,self.start+1),(3,live.SOURCE,live.APP,self.end-1),(4,'secret','unknown',0),(5,'secret','unknown',self.end),(6,'secret','unknown',self.start+2)]:
                c.execute('INSERT INTO events(shortcut_path,target_path,event_time,source,category) VALUES(?,?,?,?,?)',(str(i),'PRIVATE',stamp,src,cat))
    def test_counts_limit_and_source_semantics(self):
        with connection(self.db) as c: r=a.event_tracks(c,self.start,self.end,limit=2)
        self.assertEqual((r['records'],len(r['details']),r['limited']),(4,2,True)); self.assertNotIn('secret',str(r)); self.assertNotIn('PRIVATE',str(r))
        groups=dict(r['groups']); self.assertEqual(sum(sum(v) for v in groups.values()),4); self.assertEqual(groups['edge'][0],1); self.assertEqual(groups['live'][-1],1)
        self.assertEqual(r['details'][0][2:],('live','O','observation'))
    def test_zoom_and_optional_query(self):
        plain=a.query_view(a.ViewRequest(self.db,'timeline',self.day,quarter=1)); self.assertNotIn('tracks',plain)
        data=a.query_view(a.ViewRequest(self.db,'timeline',self.day,quarter=1,event_tracks=True)); self.assertEqual(data['tracks']['records'],3)
        self.assertEqual(data['tracks']['start'],data['timeline'][0]); self.assertEqual(data['tracks']['end'],data['timeline'][1])
    def test_cancel_and_invalid_bounds(self):
        with connection(self.db) as c:
            with self.assertRaises(QueryCancelled): a.event_tracks(c,self.start,self.end,cancelled=lambda:True)
            with self.assertRaises(ValueError): a.event_tracks(c,self.end,self.start)
