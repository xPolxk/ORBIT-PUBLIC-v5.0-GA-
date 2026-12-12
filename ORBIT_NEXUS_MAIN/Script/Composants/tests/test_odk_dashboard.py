import unittest
from scripts.odk_core.config import MODES, LABELS
from scripts.odk_core.dashboard import MODE_HELP, format_metric, step_summary, comparison_rows
from scripts.odk_core.plan import plan
from scripts.odk_core.report import parse_metrics
from tests.test_odk import ODKTests as _Base


class DashboardTests(unittest.TestCase):
    def test_all_modes_explained(self):
        self.assertEqual(set(MODES), set(MODE_HELP))
        for mode in MODES:
            self.assertTrue(set(plan(mode,mode=='validation')) <= set(LABELS))

    def test_kit_plan_never_reads_history(self):
        self.assertEqual(plan('kit'), ['odk_unit','toolkit'])
        with self.assertRaises(ValueError): plan('kit',True)

    def test_summary_does_not_count_pending_as_success(self):
        data={'steps':[{'status':s} for s in ('OK','NON_EXECUTE','ECHEC','DELAI_DEPASSE','ANNULE','EN_COURS')]}
        self.assertEqual(step_summary(data),(1,1,2,1))

    def test_metrics_and_signed_delta(self):
        self.assertEqual(format_metric('tree_cpu_mean_pct',3.2),'3.20 %')
        self.assertEqual(format_metric('max_latency_ms',12.3),'12.30 ms')
        self.assertEqual(format_metric('rows',1000000),'1 000 000')
        data={'comparison':[{'step':'benchmark','metric':'search_s','avant':.1,'apres':.2,'delta':.1}]}
        self.assertEqual(comparison_rows(data)[0][-1],'+0.100 s')
        self.assertEqual(comparison_rows({}),[])

    def test_kit_test_metrics(self):
        self.assertEqual(parse_metrics('odk_unit','Ran 7 tests in 0.1s\nOK\n'),{'tests':7})

class KitOrchestrationTests(unittest.TestCase):
    setUp=_Base.setUp
    def test_kit_only_runs_own_suite_and_tk(self):
        from unittest.mock import patch
        from scripts import odk
        def execute(args,*a,**kw):
            self.calls.append(args)
            raw='ODK_GUI_OK' if 'odk_gui_check.py' in str(args[1]) else 'Ran 7 tests in 0.1s\nOK\n'
            return 'OK',0,raw,.1
        with patch.object(odk,'execute',side_effect=execute), patch.dict(odk.os.environ,{'DISPLAY':':fake'}):
            result=odk.run(self.root,'kit')
        self.assertEqual(result['status'],'OK')
        self.assertEqual([x['id'] for x in result['steps']],['odk_unit','toolkit'])
        self.assertIn('test_odk*.py',self.calls[0])
        self.assertNotIn('test_progress',result)
        self.assertFalse(result['history_copy_requested'])

del _Base

class ReferenceTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        temp=tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup); self.folder=Path(temp.name)
        self.data={'mode':'complet','finished':True,'status':'OK','source_unchanged_during_run':True,
                   'measurement_protocol':2,'environment':{'systeme':'Linux'},'steps':[
                   {'id':'tests','status':'OK','exit_code':0,'metrics':{'tests':7}},
                   {'id':'benchmark','status':'OK','metrics':{'rows':100000,'search_s':.2}}]}

    def test_json_and_zip_without_extraction(self):
        import json, zipfile
        from scripts.odk_core.dashboard import load_reference
        from scripts.odk_core.report import compare_reports
        p=self.folder/'old.json'; p.write_text(json.dumps(self.data))
        z=self.folder/'old.zip'
        with zipfile.ZipFile(z,'w') as archive:
            archive.writestr('ODK_RAPPORT.json',p.read_bytes()); archive.writestr('../outside','never extracted')
        self.assertEqual(load_reference(p),self.data); self.assertEqual(load_reference(z),self.data)
        self.assertEqual(set(x.name for x in self.folder.iterdir()),{'old.json','old.zip'})
        self.assertEqual(compare_reports(load_reference(z),self.data)[0]['delta'],0)
        newer=dict(self.data,environment={'systeme':'Windows'})
        self.assertEqual(compare_reports(load_reference(z),newer),[])

    def test_incomplete_or_oversize_refused(self):
        import json, zipfile
        from scripts.odk_core.dashboard import load_reference
        p=self.folder/'bad.json'; p.write_text(json.dumps(dict(self.data,finished=False)))
        with self.assertRaises(ValueError): load_reference(p)
        p.write_text(json.dumps(dict(self.data,mode='kit')))
        with self.assertRaises(ValueError): load_reference(p)
        z=self.folder/'bad.zip'
        with zipfile.ZipFile(z,'w',compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('ODK_RAPPORT.json','x'*(1024*1024+1))
        with self.assertRaises(ValueError): load_reference(z)

    def test_duplicate_zip_member_refused(self):
        import json, zipfile, warnings
        from scripts.odk_core.dashboard import load_reference
        z=self.folder/'duplicate.zip'
        with warnings.catch_warnings():
            warnings.simplefilter('ignore',UserWarning)
            with zipfile.ZipFile(z,'w') as archive:
                for _ in range(2): archive.writestr('ODK_RAPPORT.json',json.dumps(self.data))
        with self.assertRaises(ValueError): load_reference(z)
