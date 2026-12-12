"""BIS.7 regression tests: lightweight setup receipt, ODK proof, aggregate equivalence."""
import copy
import io
from datetime import datetime
from pathlib import Path
import unittest
from unittest.mock import patch, Mock
from orbit.core import intelligence, explorer
from orbit.collectors import sources, details, live, system_preview
from scripts import setup_modular as modular
from scripts.odk_core import report, config

class ProbeMode(unittest.TestCase):
    def run_probe(self, light, marker, rc=0):
        def child(args, **kw):
            target=Path(args[-1])
            self.assertEqual(kw['env'].get('ORBIT_INSTALL_PROBE'), str(target) if light else None)
            target.write_text(marker,encoding='utf-8')
            return Mock(stdout=b'',returncode=rc)
        with patch.object(modular.subprocess,'run',side_effect=child):
            modular.probe(Path('.'),'pid',Path('.'),io.StringIO(),installation_only=light)
    def test_light_marker(self): self.run_probe(True,'Démarrage vérifié : code 0')
    def test_full_marker(self): self.run_probe(False,'Autotest terminé : code 0')
    def test_full_rejects_light(self):
        with self.assertRaises(RuntimeError): self.run_probe(False,'Démarrage vérifié : code 0')
    def test_light_rejects_full(self):
        with self.assertRaises(RuntimeError): self.run_probe(True,'Autotest terminé : code 0')
    def test_nonzero_refused(self):
        with self.assertRaises(RuntimeError): self.run_probe(True,'Démarrage vérifié : code 0',rc=1)

class AggregateEquality(unittest.TestCase):
    def test_bounded_examples_and_exact_counts(self):
        stamp=datetime(2026,12,10,12).timestamp()
        types=[(live.SOURCE,live.APP),(details.CHROME,details.CAT_WEB),(details.SYSTEM,details.CAT_SYSTEM),('unknown','unknown'),(sources.SRC_RECENTDOCS,sources.CAT_FILE_OPENED)]
        rows=[(i,stamp-i,*types[i%len(types)],'',next(iter(system_preview.LABELS.values()))) for i in range(300)]
        full=intelligence._summarize(rows,False,lambda:None,graph=True)
        with patch.object(explorer,'explain',wraps=explorer.explain) as explain:
            slim=intelligence._summarize(rows,False,lambda:None,graph=False)
        for k in ('records','limited','days','sources','classes','timestamp_kinds','timeline','signals'):
            self.assertEqual(full[k],slim[k],k)
        self.assertLess(explain.call_count,65)
        self.assertEqual(slim['associations']['pairs'],[])

class ReportCompatibility(unittest.TestCase):
    def fixture(self):
        skips=sorted(config.KNOWN_WINDOWS_SKIPS)
        return {'finished':True,'status':'PARTIEL','mode':'complet','environment':{'systeme':'Windows'},'measurement_protocol':2,'source_unchanged_during_run':True,'modular_install_matches_sources':True,'modular_exe_sha256':'a'*64,'modular_payload_id':'b'*64,'test_progress':{'discovered':100,'passed':95,'skipped':5,'failed':0,'expected_failures':0},'steps':[{'id':'tests','status':'NON_EXECUTE','exit_code':0,'metrics':{'tests':100,'skipped':5},'evidence':{'skipped_tests':[{'test':i.rsplit('.',1)[1],'class':i.rsplit('.',1)[0]} for i in skips]}},{'id':'exe','status':'OK','metrics':{'tree_rss_peak_mib':90,'resource_samples':10,'resource_gaps':0}}]}
    def test_actual_class_only_windows_format(self):
        self.assertTrue(report.usable_baseline(self.fixture()))
    def test_unknown_skip_refused(self):
        r=self.fixture();r['steps'][0]['evidence']['skipped_tests'][0]['test']='test_unknown'
        self.assertFalse(report.usable_baseline(r))
    def test_full_class_method_compatible(self):
        r=self.fixture()
        for e in r['steps'][0]['evidence']['skipped_tests']: e['class']+='.'+e['test']
        self.assertTrue(report.usable_baseline(r))
    def test_modular_exe_compared(self):
        a=self.fixture();b=copy.deepcopy(a);b['steps'][1]['metrics']['tree_rss_peak_mib']=80
        self.assertEqual(report.compare_reports(a,b)[0]['delta'],-10)
    def test_unverified_modular_exe_not_compared(self):
        a=self.fixture();b=copy.deepcopy(a);b['modular_install_matches_sources']=False
        self.assertEqual(report.compare_reports(a,b),[])
    def test_environment_difference_not_compared(self):
        a=self.fixture();b=copy.deepcopy(a);b['environment']['python']='different'
        self.assertEqual(report.comparison_context(a,b)[1],'ENVIRONNEMENT_DIFFERENT')

class EntryPointMode(unittest.TestCase):
    def test_exact_marker_selects_smoke_and_full_default_is_preserved(self):
        import os, runpy, sys, tempfile
        from orbit import selftest
        app=Path(__file__).resolve().parents[1]/'app.py'
        with tempfile.TemporaryDirectory() as tmp:
            for light in (True,False):
                target=Path(tmp)/('light.txt' if light else 'full.txt')
                with patch.object(sys,'argv',[str(app),'--selftest',str(target)]), patch.dict(os.environ,{'ORBIT_INSTALL_PROBE':str(target) if light else str(target)+'.other'}), patch.object(selftest,'run',return_value=0) as run:
                    with self.assertRaises(SystemExit) as result: runpy.run_path(str(app),run_name='__main__')
                    self.assertEqual(result.exception.code,0)
                if light: run.assert_called_once_with(installation_only=True)
                else: run.assert_called_once_with()
                self.assertEqual(target.read_text(encoding='utf-8').strip(),'Démarrage vérifié : code 0' if light else 'Autotest terminé : code 0')
