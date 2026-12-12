import io
import json
import random
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from datetime import date
from orbit.core import history, storage, usage
from orbit.core.db import connection
from scripts import setup_modular as modular
from scripts.odk_core import bundle, config
from scripts.odk_core.report import file_hash, numeric_metrics
from scripts.rd_modulaire import payload
from scripts.odk_probe import endurance
from tests import test_setup_modular
from types import SimpleNamespace


class SearchOracle(unittest.TestCase):
    def test_exact_unicode_and_cross_field_phrases(self):
        rng=random.Random(301)
        variants=['Straße','STRASSE','Σςσ','İ','i\u0307','K','K','%_','hello','world','a\x00b','a\tb','é','e\u0301','',None,'😀']
        terms=['strasse','σ','i\u0307','k','%_','hello world','a\x00b','a\tb','é','e\u0301','😀','absent','hello','world','b a']
        with tempfile.TemporaryDirectory() as t:
            db=Path(t)/'fixture.db'; storage.migrate_db(db)
            rows=[tuple(rng.choice(variants) for _ in range(6)) for _ in range(500)]
            with connection(db) as con:
                con.executemany('INSERT INTO events(shortcut_path,event_time,target_path,display_name,category,source,reliability,note) VALUES(?,1,?,?,?,?,?,?)',[(str(i),*(v if v is not None else '' for v in row)) for i,row in enumerate(rows)])
            for term in terms:
                expected=[i+1 for i,row in enumerate(rows) if term.casefold() in ' '.join(v or '' for v in row).casefold()][::-1]
                with patch.object(history,'RARE_MATCH_CAP',1):
                    result,count,*_=history.query_page(db,history.Filters(term=term),page_size=1000,include_ids=True)
                self.assertEqual([r[-1] for r in result],expected,term); self.assertEqual(count,len(expected))

    def test_rare_and_absent_keep_original_predicate(self):
        self.assertNotIn('contains_fold_fields',history.where(history.Filters(term='rare'),date.today())[0])
        self.assertIn('contains_fold_fields',history.where(history.Filters(term='common'),date.today(),fast_fields=True)[0])
        self.assertNotIn('contains_fold_fields',history.where(history.Filters(term='a b'),date.today(),fast_fields=True)[0])


class PackagingODK(unittest.TestCase):
    def setUp(self):
        self.fixture=test_setup_modular.ModularSetupTests(); self.fixture.setUp(); self.addCleanup(self.fixture.doCleanups)
        f=self.fixture; f.run_setup(install_only=True); self.root=f.root; self.dest=f.dest
        (self.root/'LANCER.bat').write_text('@echo off\n')
        w=modular.identity(self.root)
        self.report={'mode':'complet','finished':True,'status':'OK','odk_version':config.VERSION,'environment':{'systeme':'Windows'},
            'source_unchanged_during_run':True,'temp_cleanup_incomplete':False,'source_sha256':w['source_sha256'],
            'test_suite_sha256':w['harness_sha256'],'modular_payload_id':w['payload_id'],
            'modular_runtime_sha256':modular.checked_runtime(self.dest,w),'modular_exe_sha256':file_hash(self.dest/modular.EXE),
            'modular_install_matches_sources':True,'modular_runtime_unchanged_during_run':True,
            'steps':[{'id':'tests','status':'OK','exit_code':0,'metrics':{'tests':27}}]+[{'id':k,'status':'OK','exit_code':0,'metrics':{}} for k in ('toolkit','qt','native','exe','benchmark','soak','endurance')]}

        from scripts.qualify_rc import NATIVE, RC4_NATIVE
        self.report.update(orbit_version='inconnue',test_progress={'discovered':27,'passed':27,'skipped':0,'failed':0,'expected_failures':0})
        metrics={'tests':{'tests':27,'coverage_core_lines_pct':96,'coverage_lines_pct':74},'native':{k:1 for k in (*NATIVE,*RC4_NATIVE)},
                 'soak':{'seconds':86400,'expected':85392,'duration':85392,'max_pending':14},'benchmark':{'rows':100000,**{k:1 for k in ('insertion_s','recent_s','deep_s','search_s','export_s')}},'endurance':{'wall_seconds':15,'samples':15}}
        for step in self.report['steps']:
            step['metrics']=metrics.get(step['id'],{})
        (self.root/'docs').mkdir(); (self.root/'docs'/'QUALIFICATION_MANIFEST.json').write_text(json.dumps({'version':'inconnue','odk_version':config.VERSION,'source_sha256':w['source_sha256'],'test_suite_sha256':w['harness_sha256'],'tests_passed':27}))

    def test_rejects_missing_actual_metrics(self):
        next(s for s in self.report['steps'] if s['id']=='native')['metrics']={}
        with self.assertRaises(ValueError): modular.authorize_odk_export(self.root,self.report)

    def test_rejects_wrong_test_count(self):
        path=self.root/'docs'/'QUALIFICATION_MANIFEST.json'; value=json.loads(path.read_text()); value['tests_passed']=28; path.write_text(json.dumps(value))
        with self.assertRaises(ValueError): modular.authorize_odk_export(self.root,self.report)

    def test_export_after_exact_odk_no_rebuild(self):
        self.assertEqual(modular.authorize_odk_export(self.root,self.report),{'tests':27,'skipped':0})
        import zipfile
        archive=modular.export_runtime(self.root)
        with zipfile.ZipFile(archive) as z:
            self.assertIsNone(z.testzip()); self.assertNotIn('activity.db',z.namelist()); self.assertIn('ORBIT_RUNTIME/ORBIT-RD.exe',z.namelist())
        self.fixture.builder.assert_called_once(); self.fixture.qualify.assert_not_called()

    def test_rejects_failed_probe(self):
        self.report['steps'][-1]['status']='ECHEC'
        with self.assertRaises(ValueError): modular.authorize_odk_export(self.root,self.report)
        self.assertIsNone(modular.load_receipt(self.dest/modular.RECEIPT,modular.identity(self.root)))

    def test_rejects_changed_code_and_dll(self):
        self.fixture.change_code()
        with self.assertRaises(ValueError): modular.authorize_odk_export(self.root,self.report)
        (self.dest/'_internal'/'python.dll').write_bytes(b'changed')
        with self.assertRaises(ValueError): modular.authorize_odk_export(self.root,self.report)

    def test_rejects_absent_native_proof(self):
        self.report['modular_runtime_unchanged_during_run']=False
        with self.assertRaises(ValueError): modular.authorize_odk_export(self.root,self.report)

    def test_modular_summary_without_private_paths(self):
        folder=self.root/bundle.FOLDER/'SETUP'; folder.mkdir(parents=True)
        r=self.report
        data={'finished':True,'status':'OK','mode':'runtime_import','native_probe':'OK','payload_id':r['modular_payload_id'],
              'source_sha256':r['source_sha256'],'harness_sha256':r['test_suite_sha256'],'runtime_sha256':r['modular_runtime_sha256'],
              'elapsed_s':13.25,'stage_seconds':{str(i):1. for i in range(7)},'tests_executed':0,'private':'C:/private'}
        path=folder/'MODULAR_REPORT.json'; path.write_text(json.dumps(data))
        summary=bundle.build_summary(self.root,r)
        self.assertTrue(summary['disponible']); self.assertEqual(summary['elapsed_s'],13.25); self.assertNotIn('private',str(summary))
        data['payload_id']='b'*64; path.write_text(json.dumps(data)); self.assertFalse(bundle.build_summary(self.root,r)['disponible'])


class WorkerMetrics(unittest.TestCase):
    def test_worker_actual_endurance_and_metrics(self):
        with tempfile.TemporaryDirectory() as t:
            result=endurance(Path(t),1)
        self.assertGreaterEqual(result['wall_seconds'],1); self.assertGreaterEqual(result['samples'],1)
        self.assertIn('worker_cpu_mean_pct',numeric_metrics(result)); self.assertIn('rss_samples',numeric_metrics(result))

    def test_sleep_clock_jump_and_resume_no_fake_usage(self):
        items=[]; u=usage.Usage(sink=lambda *x:items.append(x))
        app=SimpleNamespace(executable='app.exe',pid=10,created=100)
        for mono,wall in [(1,100),(2,101),(3602,3701),(3603,3702),(3604,5000),(3605,5001)]: u.sample(app,mono,wall)
        self.assertEqual([(x[2],x[3]) for x in items],[(100,101),(3701,3702),(5000,5001)])

class ColdDependencySeparation(unittest.TestCase):
    def test_setup_only_does_not_install_odk_dependencies(self):
        from scripts import setup_cache as cache
        from unittest.mock import Mock
        root=Path(__file__).resolve().parents[1]
        required=cache.runtime_pins(cache.pins(root,include_odk=False)); stage=Mock()
        self.assertNotIn('coverage',required); self.assertNotIn('psutil',required)
        with patch.object(cache,'inventory',side_effect=[None,{'packages':required}]):
            cache.dependencies('python',root,io.StringIO(),stage,slim=True,include_odk=False)
        command=stage.call_args_list[0].args[1]
        self.assertFalse(any('coverage==' in x or 'psutil==' in x for x in command))
        self.assertIn('pyside6-essentials=='+required['pyside6-essentials'],command)
        self.assertIn('coverage',cache.pins(root)); self.assertIn('psutil',cache.pins(root))

    def test_72h_endurance_plan_rejects_discontinuous_observation(self):
        from scripts import odk
        from tests import test_odk
        f=test_odk.ODKTests(); f.setUp(); self.addCleanup(f.doCleanups)
        def execute(args,root,env,timeout,cancel,**kwargs):
            self.assertEqual(args[-1],'259200'); self.assertEqual(timeout,259260)
            return 'OK',0,'ODK_METRICS '+json.dumps({'wall_seconds':259200,'samples':20,'observation_coverage_pct':.01,'max_sample_gap_s':1000}),1
        with patch.object(odk,'execute',side_effect=execute):
            result=odk.run(f.root,'endurance',hours=72)
        self.assertEqual(result['status'],'PARTIEL'); self.assertEqual(result['steps'][0]['status'],'NON_EXECUTE')
