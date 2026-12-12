"""Independent failure cases for ODK 1.1 reporting and monitoring."""
import contextlib
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts import odk
from scripts.odk_core import process, report
from scripts.odk_core.resources import TreeMonitor, start_monitor, MIB


class FakeError(Exception): pass

class FakeProc:
    def __init__(self, pid=1, created=1., cpu=0., rss=MIB):
        self.pid=pid; self.created=created; self.cpu=cpu; self.rss=rss; self.alive=True; self.kids=[]; self.error=False
    def create_time(self): return self.created
    def is_running(self): return self.alive
    def children(self, recursive=False): return self.kids
    def oneshot(self): return contextlib.nullcontext()
    def cpu_times(self):
        if self.error: raise FakeError()
        return SimpleNamespace(user=self.cpu,system=0.)
    def memory_info(self): return SimpleNamespace(rss=self.rss)

class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.p=FakeProc(); self.now=0.; self.backend=SimpleNamespace(Process=lambda _:self.p,cpu_count=lambda:4,Error=FakeError)
        self.monitor=TreeMonitor(1,backend=self.backend,clock=lambda:self.now)
    def tick(self,n=1.): self.now+=n; self.monitor.sample()
    def test_no_samples_not_zero_cpu(self):
        self.assertEqual(self.monitor.metrics(),{'resource_samples':0,'resource_gaps':0,'tree_cpu_intervals':0,'tree_cpu_gaps':0})
    def test_single_sample_no_cpu(self):
        self.tick(); self.assertNotIn('tree_cpu_mean_pct',self.monitor.metrics())
    def test_cpu_normalized_to_all_logical_cores(self):
        self.tick(); self.p.cpu=2; self.tick(); self.assertEqual(self.monitor.metrics()['tree_cpu_mean_pct'],50)
    def test_cpu_peak_vs_mean(self):
        self.tick(); self.p.cpu=4; self.tick(); self.tick(); m=self.monitor.metrics(); self.assertEqual(m['tree_cpu_peak_pct'],100); self.assertEqual(m['tree_cpu_mean_pct'],50)
    def test_rss_peak_survives_drop(self):
        self.tick(); self.p.rss=5*MIB; self.tick(); self.p.rss=2*MIB; self.tick(); m=self.monitor.metrics(); self.assertEqual((m['tree_rss_initial_mib'],m['tree_rss_peak_mib'],m['tree_rss_last_mib']),(1,5,2))
    def test_child_rss_included(self):
        self.p.kids=[FakeProc(2,rss=3*MIB)]; self.tick(); self.assertEqual(self.monitor.metrics()['tree_rss_peak_mib'],4)
    def test_duplicate_child_not_counted_twice(self):
        child=FakeProc(2); self.p.kids=[child,child]; self.tick(); self.assertEqual(self.monitor.metrics()['tree_rss_peak_mib'],2)
    def test_new_child_cpu_not_assumed(self):
        self.tick(); self.p.kids=[FakeProc(2,cpu=500.)]; self.tick(); self.assertNotIn('tree_cpu_mean_pct',self.monitor.metrics()); self.assertEqual(self.monitor.metrics()['tree_cpu_gaps'],1)
    def test_child_cpu_counted_when_present_twice(self):
        child=FakeProc(2); self.p.kids=[child]; self.tick(); child.cpu=1; self.tick(); self.assertEqual(self.monitor.metrics()['tree_cpu_mean_pct'],25)
    def test_reused_child_pid_not_bridged(self):
        child=FakeProc(2,created=1,cpu=100); self.p.kids=[child]; self.tick(); self.p.kids=[FakeProc(2,created=2,cpu=900)]; self.tick(); self.assertNotIn('tree_cpu_mean_pct',self.monitor.metrics()); self.assertEqual(self.monitor.metrics()['tree_cpu_gaps'],1)
    def test_reused_root_rejected(self):
        self.tick(); self.p.created=2; self.tick(); self.assertEqual(self.monitor.metrics()['resource_gaps'],1)
    def test_disappeared_root_rejected(self):
        self.p.alive=False; self.tick(); self.assertEqual(self.monitor.metrics()['resource_samples'],0)
    def test_error_gap_not_bridged(self):
        self.tick(); self.p.error=True; self.tick(); self.p.error=False; self.p.cpu=100; self.tick(); self.assertNotIn('tree_cpu_mean_pct',self.monitor.metrics()); self.assertEqual(self.monitor.metrics()['resource_gaps'],1)
    def test_counter_reset_not_negative(self):
        self.p.cpu=10; self.tick(); self.p.cpu=1; self.tick(); self.assertNotIn('tree_cpu_mean_pct',self.monitor.metrics())
    def test_invalid_counter_rejected(self):
        self.p.cpu=float('nan'); self.tick(); self.assertEqual(self.monitor.metrics()['resource_gaps'],1)
    def test_zero_wall_no_division(self):
        self.tick(0); self.tick(0); self.assertNotIn('tree_cpu_mean_pct',self.monitor.metrics())
    def test_optional_backend_missing(self):
        with patch.dict(sys.modules,{'psutil':None}): self.assertIsNone(start_monitor(1))
    def test_no_pid_in_metrics(self):
        self.tick(); self.assertNotIn('pid',json.dumps(self.monitor.metrics()))

class ReportTests(unittest.TestCase):
    def test_percentage_bounds(self): self.assertEqual(report.numeric_metrics({'tree_cpu_peak_pct':101,'coverage_lines_pct':-1,'gpu_engine_peak_pct':100}),{'gpu_engine_peak_pct':100})
    def test_gpu_unknown_not_exported(self): self.assertEqual(report.parse_metrics('gpu','ODK_METRICS {"gpu_samples":2,"name":"PRIVATE","gpu_engine_peak_pct":4}'),{'gpu_samples':2,'gpu_engine_peak_pct':4})
    def test_malformed_gpu_payload(self): self.assertEqual(report.parse_metrics('gpu','ODK_METRICS {bad json}'),{})
    def test_last_summary_counts(self): self.assertEqual(report.parse_metrics('tests','Ran 2 tests in 0.1s\nOK\nRan 4 tests in 0.2s\nFAILED (errors=1, skipped=2)\n'),{'tests':4,'errors':1,'skipped':2})
    def test_failed_summary_despite_early_ok(self): self.assertFalse(report.test_summary_ok('OK\nRan 3 tests in 0.1s\nFAILED (failures=1)\n'))
    def test_ok_without_summary_not_evidence(self): self.assertFalse(report.test_summary_ok('OK\n'))
    def test_coverage_numeric_bounds(self): self.assertEqual(report.parse_metrics('tests','coverage_lines_pct: 67.25\ncoverage_branches_pct: 101\ncoverage_odk_lines_pct: 55\n'),{'coverage_lines_pct':67.25,'coverage_odk_lines_pct':55})
    def test_invalid_old_baseline_protocol(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'old'; p.write_text(json.dumps({'environment':{},'mode':'complet','measurement_protocol':1,'steps':[]})); self.assertEqual(report.previous_metrics(p,{'environment':{},'mode':'complet','measurement_protocol':2,'steps':[]}),[])
    def test_powershell_affects_harness_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); (root/'scripts').mkdir(); old=report.harness_hash(root); (root/'scripts/gpu.ps1').write_text('test'); self.assertNotEqual(old,report.harness_hash(root))
    def test_odk_requirements_affect_harness_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); old=report.harness_hash(root); (root/'requirements-odk.txt').write_text('psutil'); self.assertNotEqual(old,report.harness_hash(root))
    def test_atomic_json_failure_preserves_previous(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'report.json'; report.atomic_json(p,{'ok':True});
            with self.assertRaises(ValueError): report.atomic_json(p,{'bad':float('nan')})
            self.assertEqual(json.loads(p.read_text()),{'ok':True}); self.assertEqual(list(Path(tmp).iterdir()),[p])
    def test_gpu_deferred_in_standard_campaigns(self):
        for mode in ('performance','complet','regression'): self.assertNotIn('gpu',odk.plan(mode))
    def test_unavailable_monitor_does_not_break_child(self):
        metrics={}
        with tempfile.TemporaryDirectory() as tmp, patch.object(process,'start_monitor',return_value=None):
            result=process.execute([sys.executable,'-c','print("OK")'],Path(tmp),os.environ.copy(),5,threading.Event(),metrics_out=metrics)
        self.assertEqual(result[0],'OK'); self.assertEqual(metrics,{'resource_samples':0})
    def test_output_budget_even_after_exit(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(process,'MAX_OUTPUT',64):
            result=process.execute([sys.executable,'-c','print("x"*500)'],Path(tmp),os.environ.copy(),5,threading.Event())
        self.assertEqual(result[0],'ECHEC')
    def test_real_process_sample(self):
        # Optional backend isn't required to pass the suite; availability is separately measured by ODK.
        try: import psutil
        except ImportError: return
        metrics={}
        with tempfile.TemporaryDirectory() as tmp:
            result=process.execute([sys.executable,'-c','import time; time.sleep(1.3)'],Path(tmp),os.environ.copy(),10,threading.Event(),metrics_out=metrics)
        self.assertEqual(result[0],'OK'); self.assertGreaterEqual(metrics['resource_samples'],1); self.assertGreater(metrics['tree_rss_peak_mib'],0)

class ProgressTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.root=Path(tmp.name)
        (self.root/'orbit').mkdir(); (self.root/'orbit/__init__.py').write_text('__version__ = "2.10.1-dev1"')
        (self.root/'app.py').write_text('# fake'); (self.root/'requirements.txt').write_text('')
    def run_with(self,raw):
        def fake(args,*_,**__):
            if str(args[1]).endswith('app.py'):
                Path(args[-1]).write_text('Autotest terminé : code 0',encoding='utf-8'); return 'OK',0,'',.1
            return 'OK',0,raw,.1
        with patch.object(odk,'execute',side_effect=fake): return odk.run(self.root,'rapide')
    def test_target_below_threshold_not_achieved(self):
        r=self.run_with('Ran 499 tests in 0.1s\nOK\n'); self.assertFalse(r['test_progress']['target_reached']); self.assertEqual(r['test_progress']['target'],500)
    def test_target_achieved_only_on_positive_summary(self):
        r=self.run_with('Ran 500 tests in 0.1s\nOK\n'); self.assertTrue(r['test_progress']['target_reached'])
    def test_skipped_tests_do_not_count_toward_target_but_passes_do(self):
        r=self.run_with('Ran 501 tests in 0.1s\nOK (skipped=1)\n'); self.assertEqual(r['steps'][0]['status'],'NON_EXECUTE'); self.assertTrue(r['test_progress']['target_reached']); self.assertEqual(r['test_progress']['skipped'],1)
    def test_partial_report_exports_skip_ids_without_reason(self):
        raw="test_x (tests.test_details.Fake.test_x) ... skipped 'private user path'\nRan 2 tests in 0.1s\nOK (skipped=1)\n"
        r=self.run_with(raw)
        self.assertEqual(r['steps'][0]['evidence'],{'skipped_tests':[{'test':'test_x','class':'tests.test_details.Fake.test_x'}]})
        self.assertEqual(r['steps'][0]['status'],'NON_EXECUTE')
        self.assertNotIn('private user path',str(r))

    def test_contradictory_summary_not_success(self):
        r=self.run_with('Ran 500 tests in 0.1s\nOK (errors=1)\n'); self.assertEqual(r['status'],'ECHEC'); self.assertFalse(r['test_progress']['target_reached'])

    def test_expected_failure_not_a_pass(self):
        r=self.run_with('Ran 500 tests in 0.1s\nOK (expected failures=1)\n')
        self.assertEqual(r['steps'][0]['status'],'NON_EXECUTE'); self.assertEqual(r['test_progress']['passed'],499)
        self.assertFalse(r['test_progress']['target_reached'])
    def test_test_target_advisory(self):
        r=self.run_with('Ran 2 tests in 0.1s\nOK\n')
        self.assertTrue(r['test_target_advisory']); self.assertEqual(r['steps'][0]['status'],'OK')
        self.assertEqual(r['test_progress']['passed'],2); self.assertFalse(r['test_progress']['target_reached'])
    def test_unknown_counts_not_a_success(self):
        r=self.run_with('Ran 500 tests in 0.1s\nOK (unknown=1)\n')
        self.assertEqual(r['steps'][0]['status'],'ECHEC'); self.assertIsNone(r['test_progress']['passed'])
    def test_unexpected_success_in_failed_summary(self):
        r=self.run_with('Ran 500 tests in 0.1s\nFAILED (unexpected successes=1)\n')
        self.assertEqual(r['steps'][0]['status'],'ECHEC'); self.assertEqual(r['test_progress']['failed'],1)
    def test_duplicate_count_rejected(self):
        self.assertFalse(report.test_summary_ok('Ran 5 tests in 0.1s\nOK (skipped=0, skipped=1)\n'))
    def test_contradictory_outcomes_rejected(self):
        self.assertFalse(report.test_summary_ok('Ran 5 tests in 0.1s\nOK\nFAILED (errors=1)\n'))


class BaselineTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.p=Path(tmp.name)/'reference.json'
    def reference(self, value=2):
        return {'mode':'complet','finished':True,'status':'PARTIEL','source_unchanged_during_run':True,'measurement_protocol':2,'environment':{},'steps':[
            {'id':'tests','status':'OK','metrics':{'tests':283}},
            {'id':'benchmark','status':'OK','metrics':{'rows':100000,'search_s':value,'resource_samples':5,'tree_cpu_mean_pct':value}}]}
    def compare(self,old,new):
        self.p.write_text(json.dumps(old)); return report.previous_metrics(self.p,new)
    def test_failed_reference_ignored(self):
        old=self.reference(); old['status']='ECHEC'; self.assertEqual(self.compare(old,self.reference(3)),[])
    def test_interrupted_reference_ignored(self):
        old=self.reference(); old.pop('finished'); self.assertEqual(self.compare(old,self.reference(3)),[])
    def test_changed_sources_reference_ignored(self):
        old=self.reference(); old['source_unchanged_during_run']=False; self.assertEqual(self.compare(old,self.reference(3)),[])
    def test_failed_current_not_compared(self):
        new=self.reference(3); new['status']='ECHEC'; self.assertEqual(self.compare(self.reference(),new),[])
    def test_gap_in_resource_sampling_excluded(self):
        old=self.reference(); old['steps'][1]['metrics']['resource_gaps']=1
        self.assertEqual([x['metric'] for x in self.compare(old,self.reference(3))],['search_s'])
    def test_qualified_comparable_reference(self):
        self.assertEqual([x['metric'] for x in self.compare(self.reference(),self.reference(3))],['search_s','tree_cpu_mean_pct'])
