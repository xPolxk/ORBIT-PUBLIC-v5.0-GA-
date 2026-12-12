"""NEXUS contracts on a disposable DB, no Windows or personal data."""
import json
from datetime import date, datetime
from pathlib import Path
import tempfile
import unittest
from orbit.collectors import details, live, sources
from orbit.core import intelligence as I, storage
from orbit.core.db import connection
from orbit.core.privacy import Rules

TODAY = date(2026, 12, 9)

class NexusTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / 'fixture.db'; storage.migrate_db(self.db)
        self.req = I.parse('tout 7 jours', TODAY)

    def insert(self, rows):
        with connection(self.db) as con:
            con.executemany('INSERT INTO events(shortcut_path,event_time,source,category,target_path,display_name) VALUES(?,?,?,?,?,?)', [(str(i),datetime(2026,12,d,12).timestamp(),s,c,p,n) for i,(d,s,c,p,n) in enumerate(rows)])

    def test_strict_source_filter_applies_to_both_periods_before_cap(self):
        self.insert([(9,live.SOURCE,live.APP,r'C:\a.exe','a'), (8,details.CHROME,details.CAT_WEB,'https://example.test','example.test'), (2,details.CHROME,details.CAT_WEB,'https://example.test','example.test'), (1,details.EDGE,details.CAT_WEB,'https://example.test','example.test')])
        req=I.parse('web 7 jours source chrome',TODAY)
        r=I.investigate(self.db,req,limit=1)
        self.assertEqual(req.source,'chrome'); self.assertEqual(r['prior'].source,'chrome')
        self.assertEqual(r['current']['sources'],{'chrome':1}); self.assertEqual(r['previous']['sources'],{'chrome':1})
        self.assertFalse(r['current']['limited']); self.assertEqual(I.aggregate(r)['source_filter'],'chrome')
        for query in ('web 7 jours source inconnu','web 7 jours source chrome source edge','web 7 jours source'):
            with self.subTest(query=query),self.assertRaises(ValueError): I.parse(query,TODAY)

    def test_app_exclusion_applies_to_imported_source_identity(self):
        self.insert([(9,details.CHROME,details.CAT_WEB,'https://example.test','example.test'),(8,details.STEAM,details.CAT_GAME,'','Game'),(7,details.VLC,details.CAT_MEDIA,r'D:\video.mp4','video'),(6,live.SOURCE,live.APP,r'C:\public.exe','public')])
        rules=Rules.parse('app:chrome.exe\napp:steam.exe\napp:vlc.exe')
        r=I.investigate(self.db,self.req,rules=rules,limit=1)['current']
        self.assertEqual(r['sources'],{'live':1}); self.assertFalse(r['limited'])

    def test_repeat_groups_track_distinct_days_without_duration(self):
        self.insert([(9,live.SOURCE,live.APP,r'C:\a.exe','a'),(9,live.SOURCE,live.APP,r'C:\a.exe','a'),(7,live.SOURCE,live.APP,r'C:\a.exe','a')])
        r=I.investigate(self.db,self.req); cur=r['current']
        self.assertEqual(cur['nodes'][0]['distinct_days'],2)
        self.assertEqual(cur['days_with_traces'],2); self.assertEqual(cur['days_without_selected_traces'],5)
        self.assertEqual(cur['timestamp_kinds'],{'observation':3})
        self.assertIn('jours sans trace',I.text(r)); self.assertIn('absence de ligne ≠ inactivité',I.text(r))

    def test_browser_and_game_entities_are_lexical_and_local_only(self):
        self.insert([(9,details.CHROME,details.CAT_WEB,'https://Example.test/secret?token=secret','private'),(8,details.EDGE,details.CAT_WEB,'http://example.test/other','private'),(7,details.CHROME,details.CAT_WEB,'https://user:password@example.test/secret','private'),(6,details.STEAM,details.CAT_GAME,'','Game'),(5,details.STEAM,details.CAT_GAME,'','Game'),(4,details.STEAM,details.CAT_GAME,'','Game\nforged')])
        r=I.investigate(self.db,self.req); entities=r['current']['entities']
        self.assertEqual([(n['kind'],n['label'],n['count'],n['distinct_days']) for n in entities],[('domaine','example.test',2,2),('jeu','Game',2,2)])
        self.assertEqual(entities[0]['sources'],{'chrome':1,'edge':1})
        self.assertNotIn('secret',I.text(r)); self.assertNotIn('password',I.text(r)); self.assertNotIn('forged',I.text(r))
        data=json.dumps(I.aggregate(r)); self.assertNotIn('example.test',data); self.assertNotIn('Game',data); self.assertNotIn('entities',data)

    def test_no_physical_graph_for_malformed_browser_category(self):
        self.insert([(9,details.CHROME,live.APP,r'C:\secret.exe','x'),(8,details.CHROME,live.APP,r'C:\secret.exe','x')])
        r=I.investigate(self.db,self.req)['current']; self.assertEqual(r['nodes'],[]); self.assertEqual(r['entities'],[])

    def test_forget_recomputes_all_derivatives_without_cache(self):
        self.insert([(9,details.CHROME,details.CAT_WEB,'https://example.test','example.test'),(8,details.CHROME,details.CAT_WEB,'https://example.test','example.test')])
        self.assertEqual(I.investigate(self.db,self.req)['current']['entities'][0]['count'],2)
        self.assertEqual(storage.forget_chrome_domain(self.db,'example.test'),2)
        r=I.investigate(self.db,self.req); self.assertEqual(r['current']['entities'],[]); self.assertEqual(r['current']['records'],0)
        self.assertNotIn('example.test',I.text(r))

    def test_truncated_days_are_not_coverage(self):
        self.insert([(9,live.SOURCE,live.APP,r'C:\a.exe','a'),(8,live.SOURCE,live.APP,r'C:\a.exe','a')])
        r=I.investigate(self.db,self.req,limit=1)
        self.assertTrue(r['current']['limited']); self.assertEqual(r['current']['days_without_selected_traces'],6)
        self.assertIn('échantillon',I.text(r)); self.assertFalse(I.aggregate(r)['continuous_coverage_known'])

class NexusQualificationTests(unittest.TestCase):
    def test_beta_cannot_bypass_inherited_native_and_coverage_gates(self):
        from tests.test_rc_qualification import RCQualificationTests
        from scripts import qualify_rc as q
        f=RCQualificationTests(); f.setUp()
        f.version='5.0.0-beta1'; f.full['orbit_version']=f.setup['orbit_version']=f.version
        self.assertFalse(f.check()['automated_windows_ok'])
        f.step('native')['metrics'].update(dict.fromkeys(q.RC4_NATIVE,1))
        self.assertFalse(f.check()['automated_windows_ok'])
        f.step('tests')['metrics']['coverage_core_lines_pct']=95.2
        self.assertTrue(f.check()['automated_windows_ok'])
        self.assertFalse(f.check()['stable'])
