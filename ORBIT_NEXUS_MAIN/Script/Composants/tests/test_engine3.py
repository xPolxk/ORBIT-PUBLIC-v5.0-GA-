import json
import random
from collections import Counter
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch
from orbit.core import correlation, intelligence, history, storage, explorer
from orbit.core.db import connection
from orbit.core.privacy import Rules
from orbit.collectors import live, details, sources


class Engine3(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.db=Path(tmp.name)/'synthetic.db'; storage.migrate_db(self.db)
        self.day=date(2026,12,9); self.t=datetime(2026,12,9,12).timestamp()

    def insert(self, rows):
        with connection(self.db) as con:
            con.executemany('INSERT INTO events(shortcut_path,event_time,source,category,target_path,display_name) VALUES(?,?,?,?,?,?)', [(str(i),self.t+offset,src,cat,path,name) for i,(offset,src,cat,path,name) in enumerate(rows)])

    def read(self, **kw):
        return intelligence.investigate(self.db,intelligence.parse('tout 7 jours',self.day),**kw)

    def test_temporal_provenance(self):
        self.insert([(0,live.SOURCE,live.APP,r'C:\a.exe','a'),(30,details.CHROME,details.CAT_WEB,'https://example.com','site'),(121,details.STEAM,details.CAT_GAME,'','game')])
        report=self.read(); pairs=report['current']['associations']['pairs']
        self.assertEqual(len(pairs),2)
        self.assertEqual({e['delta_seconds'] for p in pairs for e in p['examples']},{30,91})
        self.assertIn('ni causalité',intelligence.text(report))

    def test_excluded_before_association(self):
        self.insert([(0,live.SOURCE,live.APP,r'C:\secret.exe','secret.exe'),(20,details.CHROME,details.CAT_WEB,'https://example.com','site')])
        self.assertFalse(self.read(rules=Rules.parse('app:secret.exe'))['current']['associations']['pairs'])

    def test_no_association_export(self):
        self.insert([(0,live.SOURCE,live.APP,r'C:\a.exe','a'),(20,details.CHROME,details.CAT_WEB,'https://example.com','site')]); before=self.db.read_bytes()
        report=self.read(); self.assertEqual(self.db.read_bytes(),before)
        self.assertNotIn('associations',json.dumps(intelligence.aggregate(report)))

    def test_unknown_source_ignored(self):
        self.insert([(0,'unknown','other','','x'),(0,live.SOURCE,live.APP,r'C:\a.exe','a')]); self.assertFalse(self.read()['current']['associations']['pairs'])

    def test_examples_bound_and_nearest(self):
        a=correlation.Associations(); e=explorer.explain(live.SOURCE,live.APP,self.t); d=explorer.explain(details.CHROME,details.CAT_WEB,self.t)
        for i in range(100): a.observe(i,self.t-i,e if i%2 else d)
        group=a.report()['pairs'][0]; self.assertEqual(group['count'],99); self.assertEqual(len(group['examples']),3); self.assertTrue(all(x['delta_seconds']==1 for x in group['examples']))

    def test_truncation_and_prior(self):
        self.insert([(0,live.SOURCE,live.APP,r'C:\a.exe','a'),(20,details.CHROME,details.CAT_WEB,'https://example.com','site')]); r=self.read(limit=1)
        self.assertTrue(r['current']['limited']); self.assertFalse(r['current']['associations']['pairs']); self.assertFalse(r['previous']['associations']['pairs'])

    def test_large_rare_page_order(self):
        self.insert([(i%3,live.SOURCE,live.APP,r'C:\needle.exe','needle') for i in range(1805)])
        r=history.query_page(self.db,history.Filters(term='needle'),page_size=1805,include_ids=True)
        self.assertEqual(r[1],1805); self.assertEqual(len(r[0]),1805)
        keys=[(row[1],row[-1]) for row in r[0]]; self.assertEqual(keys,sorted(keys,reverse=True))

    def test_source_filter_remains_enforced(self):
        self.insert([(0,live.SOURCE,live.APP,r'C:\a.exe','a'),(20,details.CHROME,details.CAT_WEB,'https://example.com','site')]); r=intelligence.investigate(self.db,intelligence.parse('tout 7 jours source chrome',self.day))
        self.assertEqual(r['current']['records'],1); self.assertFalse(r['current']['associations']['pairs'])

    def test_500_seeded_association_scenarios_against_oracle(self):
        rng=random.Random(301)
        candidates=[explorer.explain(src,cat,self.t) for src,cat in [(live.SOURCE,live.APP),(details.CHROME,details.CAT_WEB),(details.STEAM,details.CAT_GAME),('unknown','other')]]
        for trial in range(500):
            with self.subTest(trial=trial):
                stamp=self.t; rows=[]; a=correlation.Associations(); expected=Counter()
                for rid in range(rng.randint(0,80)):
                    stamp-=rng.choice([0,1,30,120,121]); evidence=rng.choice(candidates)
                    if evidence.evidence_class in ('O','D','I') and evidence.source_id!='other':
                        seen=set()
                        for _,prior,other in reversed(rows):
                            if prior-stamp>correlation.WINDOW_SECONDS: break
                            if other.source_id==evidence.source_id or other.source_id in seen or other.source_id=='other': continue
                            seen.add(other.source_id); expected[tuple(sorted((other.source_id,evidence.source_id)))]+=1
                    rows.append((rid,stamp,evidence)); a.observe(rid,stamp,evidence)
                self.assertEqual({tuple(x['sources']):x['count'] for x in a.report()['pairs']},dict(expected))
