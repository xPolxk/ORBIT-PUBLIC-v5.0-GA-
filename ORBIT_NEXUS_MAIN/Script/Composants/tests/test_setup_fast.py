import contextlib, io, json, struct, tempfile, threading, unittest
from pathlib import Path
from unittest.mock import patch
from scripts import setup_fast, setup_cache, build_windows
from scripts.odk_core.build_progress import BuildProgress
from scripts.odk_core.report import source_hash, harness_hash, file_hash, parse_metrics

class FastSetupTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.root=Path(tmp.name)
        (self.root/'app.py').write_text('pass'); (self.root/'requirements.txt').write_text('')
        (self.root/'scripts').mkdir(); (self.root/'scripts'/'run.py').write_text('pass')
        self.exe=self.root/'ORBIT.exe'; payload=bytearray(132); payload[:2]=b'MZ'; struct.pack_into('<I',payload,60,128); payload[128:]=b'PE\x00\x00'; self.exe.write_bytes(payload)
        self.report={'mode':'setup','status':'OK','finished':True,'source_unchanged_during_run':True,'exe_matches_last_setup':True,'report_bundle_ready':True,'source_sha256':source_hash(self.root),'test_suite_sha256':harness_hash(self.root),'exe_sha256':file_hash(self.exe),'steps':[{'id':'build','status':'OK','exit_code':0}]}
        self.receipt=self.root/'ODK_RAPPORT_SETUP.json'; self.manifest=self.root/'.odk-build.json'; self.save()
        self.manifest.write_text(json.dumps({k:self.report[k] for k in ('source_sha256','exe_sha256')}))
    def save(self): self.receipt.write_text(json.dumps(self.report))
    def test_exact_verified_and_no_new_report(self):
        before=self.receipt.read_bytes()
        with contextlib.redirect_stdout(io.StringIO()) as out: self.assertEqual(setup_fast.main(self.root),0)
        self.assertIn('Aucune recompilation',out.getvalue()); self.assertEqual(before,self.receipt.read_bytes())
    def test_code_change_forces_full(self):
        (self.root/'app.py').write_text('pass # new'); self.assertFalse(setup_fast.verified(self.root))
    def test_harness_change_forces_full(self):
        (self.root/'scripts'/'run.py').write_text('pass # new'); self.assertFalse(setup_fast.verified(self.root))
    def test_exe_change_forces_full(self):
        with self.exe.open('ab') as f: f.write(b'changed')
        self.assertFalse(setup_fast.verified(self.root))
    def test_missing_corrupt_or_contradictory_receipt(self):
        for key,val in [('finished',False),('status','ECHEC'),('report_bundle_ready',False),('exe_matches_last_setup',False),('steps',[{'id':'build','status':'OK','exit_code':1}])]:
            with self.subTest(key=key):
                original=self.report[key]; self.report[key]=val; self.save(); self.assertFalse(setup_fast.verified(self.root)); self.report[key]=original
        self.receipt.write_text('broken'); self.assertFalse(setup_fast.verified(self.root)); self.receipt.unlink(); self.assertFalse(setup_fast.verified(self.root))
    def test_invalid_manifest(self):
        self.manifest.write_text('{}'); self.assertFalse(setup_fast.verified(self.root))
    def test_busy_build_refuses_fast_path(self):
        with build_windows.build_lock(self.root),contextlib.redirect_stdout(io.StringIO()): self.assertEqual(setup_fast.main(self.root),2)

class AnalysisCacheTests(unittest.TestCase):
    def test_analysis_reused_only_for_exact_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp); first=setup_cache.build_paths(base,'a'*64)
            self.assertFalse(first[2]); (first[1]/'Analysis-00.toc').write_text('old')
            self.assertEqual(setup_cache.build_paths(base,'a'*64),(first[0],first[1],True))
            second=setup_cache.build_paths(base,'b'*64); self.assertFalse(second[2]); self.assertFalse((second[1]/'Analysis-00.toc').exists())
            with self.assertRaises(ValueError): setup_cache.build_paths(base,'../escape')

class PreflightTests(unittest.TestCase):
    def test_parallel_runs_both_and_preserves_evidence_order(self):
        source_started=threading.Event(); unit_started=threading.Event(); log=io.StringIO()
        def source(candidate,target,**kwargs):
            source_started.set(); self.assertTrue(unit_started.wait(3)); self.assertIsNone(kwargs['output'])
            target.write('=== Autotest sources : Qt réel ===\nAutotest sources : code 0\n')
        def units(label,args,target,root):
            unit_started.set(); self.assertTrue(source_started.wait(3)); self.assertIn('--quiet',args)
            msg='=== Tests automatisés ===\nRan 9 tests in 0.1s\nOK\n'; target.write(msg); print(msg,end='')
        with patch.object(build_windows,'parallel_preflight_enabled',return_value=True),patch.object(build_windows,'run_selftest',side_effect=source),patch.object(build_windows,'run_stage',side_effect=units),contextlib.redirect_stdout(io.StringIO()) as out:
            build_windows.preflight(Path('.'),'python',Path('.'),BuildProgress(),log)
        text=out.getvalue(); self.assertLess(text.index('Tests automatisés'),text.index('Autotest sources')); self.assertEqual(parse_metrics('build',text)['tests'],9)
        self.assertEqual(parse_metrics('build',text)['preflight_parallel'],1)
    def test_parallel_source_failure_blocks(self):
        with patch.object(build_windows,'parallel_preflight_enabled',return_value=True),patch.object(build_windows,'run_selftest',side_effect=RuntimeError('probe failed')),patch.object(build_windows,'run_stage'),contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'probe failed'): build_windows.preflight(Path('.'),'python',Path('.'),BuildProgress(),io.StringIO())
    def test_unit_failure_blocks_even_if_source_ok(self):
        with patch.object(build_windows,'parallel_preflight_enabled',return_value=True),patch.object(build_windows,'run_selftest'),patch.object(build_windows,'run_stage',side_effect=RuntimeError('tests failed')),contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError,'tests failed'): build_windows.preflight(Path('.'),'python',Path('.'),BuildProgress(),io.StringIO())
