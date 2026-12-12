"""Regression gates for fast SETUP. No Windows binary claimed by mocks."""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from scripts import setup_cache, run_tests
from scripts.odk_core.report import parse_metrics, unittest_summary


class CacheTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.root=Path(tmp.name)
        (self.root/'requirements.txt').write_text('PySide6==6.12.1\npywin32==312\n')
        (self.root/'requirements-odk.txt').write_text('coverage==7.13.3\n')
        self.info={'packages':setup_cache.pins(self.root)}

    def test_pins_match_exactly_and_unknown_syntax_disables_shortcut(self):
        self.assertTrue(setup_cache.matches(setup_cache.pins(self.root),self.info))
        wrong={'packages':dict(self.info['packages'],pyside6='0')}
        self.assertFalse(setup_cache.matches(setup_cache.pins(self.root),wrong))
        (self.root/'requirements.txt').write_text('PySide6>=6\n')
        self.assertIsNone(setup_cache.pins(self.root))
        self.assertFalse(setup_cache.matches(None,self.info))

    def test_warm_dependencies_check_without_install(self):
        from unittest.mock import Mock
        stage=Mock()
        with patch.object(setup_cache,'inventory',return_value=self.info),contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(setup_cache.dependencies('python',self.root,io.StringIO(),stage),self.info)
        self.assertEqual(stage.call_count,1)
        self.assertEqual(stage.call_args.args[1][-1],'check')
        self.assertIn('dependencies_reused 1',out.getvalue())

    def test_install_if_version_changes_and_recheck(self):
        from unittest.mock import Mock
        stage=Mock()
        with patch.object(setup_cache,'inventory',side_effect=[None,self.info]),contextlib.redirect_stdout(io.StringIO()):
            setup_cache.dependencies('python',self.root,io.StringIO(),stage)
        self.assertIn('install',stage.call_args_list[0].args[1]); self.assertEqual(stage.call_args_list[1].args[1][-1],'check')

    def test_broken_environment_never_accepted(self):
        from unittest.mock import Mock
        with patch.object(setup_cache,'inventory',return_value=None):
            with self.assertRaisesRegex(RuntimeError,'incohérent'):
                setup_cache.dependencies('python',self.root,io.StringIO(),Mock())

    def test_cache_reused_only_after_success_and_consumed_on_start(self):
        first,reused=setup_cache.begin_cache(self.root,'A'); self.assertFalse(reused)
        setup_cache.finish_cache(self.root,'A',first)
        second,reused=setup_cache.begin_cache(self.root,'A'); self.assertTrue(reused); self.assertEqual(first,second)
        third,reused=setup_cache.begin_cache(self.root,'A'); self.assertFalse(reused); self.assertNotEqual(second,third)
        setup_cache.finish_cache(self.root,'A',third)
        fourth,reused=setup_cache.begin_cache(self.root,'B'); self.assertFalse(reused); self.assertNotEqual(third,fourth)
        self.assertTrue(first.exists())

    def test_cache_marker_rejects_escape_and_malformed_json(self):
        base=self.root/'.build'; base.mkdir(); marker=base/'cache-ready.json'
        marker.write_text(json.dumps({'key':'A','folder':'../outside'}))
        selected,reused=setup_cache.begin_cache(self.root,'A'); self.assertFalse(reused); self.assertEqual(selected.parent,base)
        marker.write_text('broken')
        self.assertFalse(setup_cache.begin_cache(self.root,'A')[1])

    def test_recipe_change_and_dependency_change_invalidate_binary_cache(self):
        (self.root/'scripts').mkdir(); recipe=self.root/'scripts'/'build_windows.py'; recipe.write_text('A')
        first=setup_cache.cache_key(self.root,self.info)
        self.assertNotEqual(first,setup_cache.cache_key(self.root,{'packages':{}}))
        recipe.write_text('B'); self.assertNotEqual(first,setup_cache.cache_key(self.root,self.info))


class ParallelTests(unittest.TestCase):
    def test_groups_cover_each_module_exactly_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); (root/'tests').mkdir()
            for i in range(9): (root/'tests'/f'test_{i}.py').write_text('x'*i)
            groups=run_tests.module_groups(root,4)
            self.assertEqual(sorted(x for g in groups for x in g),[f'tests.test_{i}' for i in range(9)])

    def test_aggregate_preserves_counts_and_skips(self):
        results=[subprocess.CompletedProcess([],0,'Ran 5 tests in 0.1s\nOK (skipped=1)\n'),subprocess.CompletedProcess([],0,'Ran 7 tests in 0.2s\nOK\n')]
        with patch.object(run_tests,'module_groups',return_value=[['a'],['b']]),patch.object(run_tests,'run_group',side_effect=results),contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(run_tests.parallel(Path('.'),2),0)
        self.assertEqual(unittest_summary(out.getvalue()),(True,{'tests':12,'skipped':1}))

    def test_missing_or_failed_group_blocks_publication(self):
        for bad in (subprocess.CompletedProcess([],1,'Ran 2 tests in 0.1s\nFAILED (failures=1)\n'),subprocess.CompletedProcess([],0,'no evidence')):
            with patch.object(run_tests,'module_groups',return_value=[['a'],['b']]),patch.object(run_tests,'run_group',side_effect=[bad,subprocess.CompletedProcess([],0,'Ran 7 tests in 0.2s\nOK\n')]),contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(run_tests.parallel(Path('.'),2),1)

    def test_odk_reports_each_stage_and_cache_flag_without_paths(self):
        raw='=== Tests automatisés ===\nRan 12 tests in 0.1s\nOK (skipped=1)\nODK_BUILD_TIMING 2 0.123\n=== Compilation PyInstaller ===\nODK_BUILD_TIMING 4 2.5\nODK_BUILD_FLAG dependencies_reused 1\nODK_BUILD_FLAG pyinstaller_cache_reused 0\nODK_BUILD_FLAG private 1\n'
        self.assertEqual(parse_metrics('build',raw),{'tests':12,'skipped':1,'build_tests_s':.123,'build_pack_s':2.5,'dependencies_reused':1,'pyinstaller_cache_reused':0})
        self.assertNotIn('tests',parse_metrics('build',raw.replace('=== Compilation PyInstaller ===','ODK_PARALLEL_INCOMPLETE\n=== Compilation PyInstaller ===')))

    def test_custom_discovery_uses_serial_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); folder=root/'tests'; folder.mkdir()
            (folder/'test_one.py').write_text('def load_tests(loader, tests, pattern): return tests')
            self.assertEqual(run_tests.module_groups(root,4),[])



class BuildPipelineTests(unittest.TestCase):
    def test_warm_build_fresh_candidate_and_failed_probe_preserves_exe(self):
        import os
        import struct
        from types import SimpleNamespace
        from scripts import build_windows
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); (root/'scripts').mkdir(); (root/'scripts'/'build_windows.py').write_text('recipe')
            (root/'app.py').write_text('# first'); (root/'requirements.txt').write_text('')
            flags=[]; payload=bytearray(132); payload[:2]=b'MZ'; struct.pack_into('<I',payload,60,128); payload[128:]=b'PE\x00\x00'
            def stage(label,args,log,root,**kw):
                if label=='Compilation PyInstaller':
                    args=list(args); dest=Path(args[args.index('--distpath')+1]); candidate=dest/'ORBIT.exe'
                    self.assertFalse(candidate.exists()); self.assertNotIn('--clean',args)
                    candidate.write_bytes(payload+bytes([len(flags)])); flags.append(kw['extra_env']['PYINSTALLER_CONFIG_DIR'])
            def probe(candidate,log,**kw):
                if kw.get('label')=='Autotest sources': return
                if len(flags)==3: raise RuntimeError('simulated EXE failure')
                self.assertTrue(build_windows.is_windows_executable(candidate))
            with patch.object(build_windows,'os',SimpleNamespace(name='nt',pathsep=';',replace=os.replace)), \
                    patch.object(setup_cache,'dependencies',return_value={'packages':{}}), \
                    patch.object(build_windows,'run_stage',side_effect=stage), \
                    patch.object(build_windows,'run_selftest',side_effect=probe), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(build_windows.build(io.StringIO(),root),0)
                (root/'app.py').write_text('# second')
                self.assertEqual(build_windows.build(io.StringIO(),root),0)
                second=(root/'ORBIT.exe').read_bytes(); self.assertEqual(flags[0],flags[1])
                with self.assertRaisesRegex(RuntimeError,'simulated EXE failure'): build_windows.build(io.StringIO(),root)
                self.assertEqual((root/'ORBIT.exe').read_bytes(),second)
                self.assertFalse((root/'.build'/'cache-ready.json').exists())
                self.assertEqual(build_windows.build(io.StringIO(),root),0)
                self.assertNotEqual(flags[2],flags[3])

class TelemetryTests(unittest.TestCase):
    def test_parent_record_overrides_simulated_test_output(self):
        import json
        values={str(i):float(i+1) for i in range(7)}
        values.update(build_total_s=30.,dependencies_reused=1,build_source_probe_wall_s=4.5)
        raw='ODK_BUILD_TIMING 0 0.000\nODK_BUILD_FLAG dependencies_reused 0\nODK_SOURCE_PROBE_WALL 0.0\nODK_BUILD_TELEMETRY '+json.dumps(values)+'\n'
        result=parse_metrics('build',raw)
        self.assertEqual(result['build_env_s'],1.)
        self.assertEqual(result['dependencies_reused'],1)
        self.assertEqual(result['build_source_probe_wall_s'],4.5)
        self.assertEqual(result['build_unaccounted_s'],2.)

    def test_worker_count_on_twelve_logical_cpus_and_override(self):
        self.assertEqual(run_tests.worker_count({},12),6)
        self.assertEqual(run_tests.worker_count({'ORBIT_SETUP_SERIAL':'1','ORBIT_SETUP_WORKERS':'9'},12),1)
        self.assertEqual(run_tests.worker_count({'ORBIT_SETUP_WORKERS':'4'},12),4)
        self.assertEqual(run_tests.worker_count({'ORBIT_SETUP_WORKERS':'999'},12),12)
        self.assertEqual(run_tests.worker_count({'ORBIT_SETUP_WORKERS':'bad'},12),6)
        self.assertEqual(run_tests.worker_count({'ORBIT_SETUP_WORKERS':'-3'},12),1)

    def test_isolated_telemetry_overrides_or_discards_stdout_timings(self):
        from scripts.odk_core.build_progress import BuildProgress,read_telemetry
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'progress.json'; tracker=BuildProgress(path,timings=True)
            with contextlib.redirect_stdout(io.StringIO()):
                for i in range(7):
                    with tracker.stage(i): pass
                tracker.measurements['dependencies_reused']=1; tracker.finish()
            sidecar=read_telemetry(path); self.assertIsNotNone(sidecar)
            raw='ODK_BUILD_TIMING 0 999.0\nODK_BUILD_FLAG dependencies_reused 0\n'
            self.assertEqual(parse_metrics('build',raw,build_telemetry=sidecar)['dependencies_reused'],1)
            self.assertEqual(parse_metrics('build',raw,build_telemetry={}),{})
            path.with_suffix('.telemetry.json').write_text('{}')
            self.assertIsNone(read_telemetry(path))
