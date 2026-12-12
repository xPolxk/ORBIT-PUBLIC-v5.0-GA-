"""ODK orchestration, privacy, fail-closed reports, cancellation and ownership."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from scripts import odk


class ODKTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.root=Path(tmp.name)
        (self.root/'orbit').mkdir(); (self.root/'orbit'/'__init__.py').write_text('__version__ = "2.10.1-dev1"')
        (self.root/'app.py').write_text('# fake'); (self.root/'requirements.txt').write_text('')
        self.calls=[]
    def fake_execute(self,args,root,env,timeout,cancel,**kwargs):
        self.calls.append((args,env,kwargs)); raw='Ran 222 tests in 0.1s\n\nOK\n'
        if 'app.py' in str(args[1]):
            Path(args[-1]).write_text('Autotest terminé : code 0',encoding='utf-8'); raw=''
        return 'OK',0,raw,.1
    def run_fake(self,mode='rapide',**kwargs):
        with patch.object(odk,'execute',side_effect=self.fake_execute):
            return odk.run(root=self.root,mode=mode,**kwargs)
    def test_modular_runtime_rechecked_after_later_step(self):
        from types import SimpleNamespace
        from tests.test_setup_auto import fixture, deployment
        from scripts import setup_modular as modular
        for tamper in (False, True):
            with self.subTest(tamper=tamper), tempfile.TemporaryDirectory() as t:
                root=Path(t)/'app'; fixture(root); deployment(root,install_only=True)
                (root/'.orbit-launch-mode').write_text('modular')
                def execute(args,*rest,**kwargs):
                    if Path(args[0]).name==modular.EXE:
                        Path(args[-1]).write_text('Autotest terminé : code 0',encoding='utf-8')
                        return 'OK',0,'',.1
                    if tamper: (root/modular.RUNTIME/'_internal'/'python.dll').write_bytes(b'changed')
                    return 'OK',0,'Ran 1 test in 0.1s\nOK\n',.1
                os_proxy=SimpleNamespace(**vars(os)); os_proxy.name='nt'
                with patch.object(odk,'os',os_proxy),patch.object(odk,'plan',return_value=['exe','tests']),patch.object(odk,'execute',side_effect=execute):
                    result=odk.run(root,'complet')
                self.assertEqual(result['modular_runtime_unchanged_during_run'],not tamper)
                self.assertEqual(result['steps'][0]['status'],'ECHEC' if tamper else 'OK')
                if tamper:
                    self.assertEqual(result['steps'][0]['evidence']['runtime_first_differing_file'],'_internal/python.dll')
                    self.assertEqual(result['steps'][0]['evidence']['runtime_changed_count'],1)

    def test_plans_and_opt_in(self):
        self.assertIn('tests',odk.plan('rapide')); self.assertNotIn('copy',odk.plan('complet'))
        self.assertEqual(odk.plan('complet',True)[-1],'copy'); self.assertEqual(odk.plan('setup'),['build'])
        self.assertEqual(odk.plan('validation',True),['copy'])
        with self.assertRaises(ValueError): odk.plan('validation')
        self.assertEqual(odk.plan('stress'),['tests','benchmark','soak','endurance'])
    def test_aggregate_only(self):
        r=self.run_fake(); data=json.dumps(r)
        self.assertNotIn(str(self.root),data); self.assertEqual(r['steps'][0]['metrics']['tests'],222)
        self.assertEqual(r['orbit_version'],'2.10.1-dev1'); self.assertTrue(r['finished']); self.assertTrue(r['source_unchanged_during_run'])
        self.assertEqual(json.loads((self.root/odk.REPORT).read_text()),r)
    def test_child_environment_isolated(self):
        with patch.dict(os.environ,{'LOCALAPPDATA':'PRIVATE_LOCAL','APPDATA':'PRIVATE_APP','PYTHONPATH':'PRIVATE_PATH'}):
            self.run_fake()
        for _,env,_ in self.calls:
            self.assertNotEqual(env['LOCALAPPDATA'],'PRIVATE_LOCAL'); self.assertNotEqual(env['APPDATA'],'PRIVATE_APP')
            self.assertNotIn('PYTHONPATH',env); self.assertEqual(env['QT_QPA_PLATFORM'],'offscreen')
    def test_error_output_never_shared(self):
        raw='File "C:\\Users\\PRIVATE\\orbit\\core\\db.py", line 12\nRuntimeError: https://secret.example/private\n'
        with patch.object(odk,'execute',return_value=('ECHEC',1,raw,.2)):
            r=odk.run(self.root,'rapide')
        self.assertEqual(r['status'],'ECHEC'); data=json.dumps(r)
        self.assertNotIn('PRIVATE',data); self.assertNotIn('secret.example',data)
        self.assertIn('orbit/core/db.py',data); self.assertIn('RuntimeError',data)
    def test_success_without_test_summary_fails(self):
        with patch.object(odk,'execute',return_value=('OK',0,'fake positive',.1)):
            r=odk.run(self.root,'rapide')
        self.assertEqual(r['status'],'ECHEC'); self.assertEqual(r['steps'][0]['status'],'ECHEC')
        self.assertEqual(r['steps'][1]['status'],'ECHEC')
    def test_cancelled_before_launch(self):
        event=threading.Event(); event.set(); r=self.run_fake(cancel=event)
        self.assertFalse(self.calls); self.assertEqual(r['status'],'ANNULE'); self.assertTrue(r['finished'])
        self.assertTrue(all(s['status']=='ANNULE' for s in r['steps']))
    def test_missing_qt_marker_is_skipped(self):
        def execute(args,*rest,**kwargs):
            if 'app.py' in str(args[1]):
                Path(args[-1]).write_text("ModuleNotFoundError: No module named 'PySide6'",encoding='utf-8')
                return 'ECHEC',1,'',.1
            return 'OK',0,'Ran 1 test in 0.1s\nOK\n',.1
        with patch.object(odk,'execute',side_effect=execute): r=odk.run(self.root,'rapide')
        self.assertEqual(r['steps'][1]['status'],'NON_EXECUTE'); self.assertNotEqual(r['status'],'OK')
    def test_report_replaces_old_success_even_when_cancelled(self):
        a=self.run_fake(); event=threading.Event(); event.set(); b=self.run_fake(cancel=event)
        self.assertNotEqual(a['run_id'],b['run_id']); self.assertEqual(b['status'],'ANNULE')
        self.assertEqual(json.loads((self.root/odk.PREVIOUS).read_text())['run_id'],a['run_id'])
    def test_lock_excludes_second_run(self):
        with odk.exclusive(self.root):
            with self.assertRaises(OSError):
                with odk.exclusive(self.root): pass
        with odk.exclusive(self.root): pass
    def test_fingerprints_detect_edits(self):
        before=odk.source_hash(self.root); (self.root/'app.py').write_text('# changed')
        self.assertNotEqual(odk.source_hash(self.root),before)
    def test_change_midrun_fails(self):
        def changed(*args,**kwargs):
            (self.root/'app.py').write_text('# changed'); return self.fake_execute(*args,**kwargs)
        with patch.object(odk,'execute',side_effect=changed): r=odk.run(self.root,'rapide')
        self.assertFalse(r['source_unchanged_during_run']); self.assertEqual(r['status'],'ECHEC')
    def test_metrics_allowlist(self):
        self.assertEqual(odk.numeric_metrics({'samples':10,'secret':'foo','duration':float('nan'),'cpu_seconds':True,'rows':10**500}),{'samples':10})
        self.assertEqual(odk.parse_metrics('endurance','ODK_METRICS {"samples":3,"private":"SECRET"}'),{'samples':3})
    def test_previous_comparison_numeric_only(self):
        def make(value):
            return {'mode':'complet','finished':True,'status':'OK','source_unchanged_during_run':True,'measurement_protocol':2,'environment':{'systeme':'test'},'steps':[{'id':'tests','status':'OK','metrics':{'tests':222}},{'id':'benchmark','status':'OK','metrics':{'rows':100000,'search_s':value,'private':'SECRET'}}]}
        p=self.root/'baseline.json'; p.write_text(json.dumps(make(2)))
        self.assertEqual(odk.previous_metrics(p,make(3)),[{'step':'benchmark','metric':'search_s','avant':2,'apres':3,'delta':1}])
        r=make(3); r['steps'][1]['metrics']['rows']=1; self.assertEqual(odk.previous_metrics(p,r),[])
    def test_atomic_report_does_not_follow_hardlink(self):
        secret=self.root/'original'; secret.write_bytes(b'PRIVATE'); report=self.root/odk.REPORT
        try: os.link(secret,report)
        except OSError: self.skipTest('hardlink unavailable')
        odk.atomic_json(report,{'state':'ok'}); self.assertEqual(secret.read_bytes(),b'PRIVATE')
    def test_real_child_timeout(self):
        state,code,raw,elapsed=odk.execute([sys.executable,'-c','import time; time.sleep(20)'],self.root,os.environ.copy(),.2,threading.Event())
        self.assertEqual(state,'DELAI_DEPASSE'); self.assertLess(elapsed,15); self.assertNotEqual(code,0)
    def test_real_child_cancel(self):
        event=threading.Event(); timer=threading.Timer(.2,event.set); timer.start()
        try: state,_,_,_=odk.execute([sys.executable,'-c','import time; time.sleep(20)'],self.root,os.environ.copy(),10,event)
        finally: timer.cancel(); timer.join()
        self.assertEqual(state,'ANNULE')
    def test_deferred_cancel_finishes_private_cleanup(self):
        event=threading.Event(); timer=threading.Timer(.15,event.set); timer.start()
        try: state,code,raw,_=odk.execute([sys.executable,'-c','import time; time.sleep(.5); print("cleanup complete")'],self.root,os.environ.copy(),5,event,defer_cancel=True)
        finally: timer.cancel(); timer.join()
        self.assertEqual(state,'OK'); self.assertEqual(code,0); self.assertIn('cleanup complete',raw)
    def test_real_child_nonzero(self):
        state,code,raw,_=odk.execute([sys.executable,'-c','print("error"); raise SystemExit(7)'],self.root,os.environ.copy(),5,threading.Event())
        self.assertEqual((state,code),('ECHEC',7)); self.assertIn('error',raw)
    def test_private_validation_requires_explicit_flag(self):
        with self.assertRaises(ValueError): odk.run(self.root,'validation')
        self.assertFalse((self.root/odk.REPORT).exists())
    def test_non_windows_setup_never_builds(self):
        if os.name=='nt': self.skipTest('Linux only')
        with patch.object(odk,'execute',side_effect=AssertionError('unexpected build')):
            r=odk.run(self.root,'setup')
        self.assertEqual(r['status'],'PARTIEL'); self.assertEqual(r['steps'][0]['status'],'NON_EXECUTE')
    def test_native_probe_metrics_on_real_worker(self):
        from scripts.odk_probe import endurance
        r=endurance(self.root,1)
        self.assertGreaterEqual(r['wall_seconds'],1); self.assertGreaterEqual(r['samples'],1)
        self.assertGreaterEqual(r['cpu_seconds'],0)

    def test_windows_crlf_results(self):
        self.assertEqual(odk.parse_metrics('tests','Ran 222 tests in 0.1s\r\n\r\nOK\r\n'),{'tests':222})
        self.assertEqual(odk.parse_metrics('benchmark','Insertion : 1.3 s\r\nWindows | 100000 lignes synthétiques\r\n'),{'insertion_s':1.3,'rows':100000})
        def execute(args,*rest,**kwargs):
            if 'app.py' in str(args[1]):
                Path(args[-1]).write_bytes('Autotest terminé : code 0\r\n'.encode()); return 'OK',0,'',.1
            return 'OK',0,'Ran 1 test in 0.1s\r\nOK\r\n',.1
        with patch.object(odk,'execute',side_effect=execute): r=odk.run(self.root,'rapide')
        self.assertEqual(r['steps'][0]['status'],'OK'); self.assertEqual(r['steps'][1]['status'],'OK')
