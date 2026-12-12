"""Regression tests for the aggregated day reader and partial Windows baselines."""
from datetime import date, datetime
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from orbit.collectors import sources, live, details
from orbit.core import storage, analytics, explorer_workspace as w, explorer
from orbit.core.db import connection
from scripts.odk_core import report
from scripts.odk_core.config import KNOWN_WINDOWS_SKIPS


class DayAggregationTests(unittest.TestCase):
    def test_grouped_day_equals_independent_row_reference(self):
        day=date(2026,12,8); start,end=analytics.day_bounds(day)
        candidates=[(live.SOURCE,live.APP),(live.SOURCE,live.APP_GONE),(details.CHROME,details.CAT_WEB),
                    (details.VLC,details.CAT_MEDIA),(sources.SRC_JUMPLIST+' PRIVATE','unknown'),('unknown',None),
                    ('UNKNOWN','foo'),(details.CHROME,'invalid')]
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/'test.db'; storage.migrate_db(db)
            with connection(db) as con:
                rows=[(str(i),stamp,src,cat) for i,(stamp,(src,cat)) in enumerate((stamp,pair) for stamp in (start-1,start,start+0.125,start+1,end-1,end,0,'bad',float('inf')) for pair in candidates)]
                con.executemany('INSERT INTO events(shortcut_path,event_time,source,category) VALUES(?,?,?,?)',rows)
                reference=[]; groups={}
                for rid,src,cat,stamp in con.execute('SELECT id,source,category,event_time FROM events ORDER BY event_time DESC,id DESC'):
                    dt=explorer.utc_stamp(stamp)
                    if dt is None or not start<=stamp<end: continue
                    sid=explorer.source_id(src); cls,kind,_=explorer._semantics(sid,cat)
                    groups[(sid,cls)]=groups.get((sid,cls),0)+1
                    reference.append((rid,dt.isoformat(),sid,cls,kind))
            r=w.day_report(db,day,limit=7)
            self.assertEqual(r['records'],len(reference)); self.assertEqual(r['groups'],groups)
            self.assertEqual(r['events'],tuple(reference[:7])); self.assertTrue(r['limited'])
            self.assertNotIn('PRIVATE',str(r))
            comp=w.compare_days(db,date(2026,12,7),day)
            self.assertEqual(comp['second']['groups'],groups)

    def test_only_visible_rows_need_datetime_conversion(self):
        day=date(2026,12,8); start,end=analytics.day_bounds(day)
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/'test.db'; storage.migrate_db(db)
            with connection(db) as con:
                con.executemany('INSERT INTO events(shortcut_path,event_time,source) VALUES(?,?,?)',((str(i),start+i,'synthetic') for i in range(1000)))
            with patch.object(explorer,'utc_stamp',wraps=explorer.utc_stamp) as stamp:
                r=w.day_report(db,day,limit=3)
                self.assertEqual(r['records'],1000); self.assertEqual(stamp.call_count,3)
            with patch.object(explorer,'utc_stamp',wraps=explorer.utc_stamp) as stamp:
                r=w.compare_days(db,date(2026,12,7),day)
                self.assertEqual(r['second']['records'],1000); self.assertEqual(stamp.call_count,0)


class PartialBaselineTests(unittest.TestCase):
    def fixture(self, value=2):
        names=sorted(KNOWN_WINDOWS_SKIPS)
        return {'mode':'complet','finished':True,'status':'PARTIEL','source_unchanged_during_run':True,
                'measurement_protocol':2,'environment':{'systeme':'Windows'},'exe_matches_last_setup':True,
                'test_progress':{'discovered':100,'passed':95,'skipped':5,'failed':0,'expected_failures':0},
                'steps':[{'id':'tests','status':'NON_EXECUTE','exit_code':0,'metrics':{'tests':100,'skipped':5},
                    'evidence':{'skipped_tests':[{'class':n,'test':n.rsplit('.',1)[-1]} for n in names]}},
                    {'id':'benchmark','status':'OK','metrics':{'rows':100000,'search_s':value}},
                    {'id':'exe','status':'OK','metrics':{'resource_samples':5,'resource_gaps':0,'tree_rss_peak_mib':value}}]}

    def compare(self,old,new):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'old.json'; p.write_text(json.dumps(old))
            return report.previous_metrics(p,new)

    def test_known_windows_skips_allow_comparisons_not_full_qualification(self):
        old,new=self.fixture(),self.fixture(3)
        self.assertTrue(report.usable_baseline(old))
        self.assertEqual([x['metric'] for x in self.compare(old,new)],['search_s','tree_rss_peak_mib'])
        self.assertEqual(new['status'],'PARTIEL')

    def test_incomplete_or_unexpected_skip_proof_refused(self):
        for change in ('unknown','duplicate','missing','failed','all_skipped','bad_progress','wrong_os','missing_exit'):
            with self.subTest(change=change):
                r=self.fixture(); step=r['steps'][0]; entries=step['evidence']['skipped_tests']
                if change=='unknown': entries[0]={'class':'tests.unknown.test_bad','test':'test_bad'}
                elif change=='duplicate': entries[0]=copy.deepcopy(entries[1])
                elif change=='missing': entries.pop()
                elif change=='failed': step['metrics']['expected_failures']=1
                elif change=='all_skipped': step['metrics']['tests']=5
                elif change=='bad_progress': r['test_progress']['passed']=100
                elif change=='wrong_os': r['environment']['systeme']='Linux'
                else: step.pop('exit_code')
                self.assertFalse(report.usable_baseline(r))
                self.assertEqual(self.compare(r,self.fixture()),[])

    def test_unverified_exe_not_compared(self):
        new=self.fixture(3); new['exe_matches_last_setup']=False
        self.assertEqual([x['metric'] for x in self.compare(self.fixture(),new)],['search_s'])

    def test_core_coverage_metric_is_numeric_only(self):
        data=report.parse_metrics('tests','coverage_core_lines_pct: 96.25\ncoverage_lines_pct: 74.2\n')
        self.assertEqual(data,{'coverage_core_lines_pct':96.25,'coverage_lines_pct':74.2})
        self.assertEqual(report.parse_metrics('tests','coverage_core_lines_pct: 101\n'),{})
