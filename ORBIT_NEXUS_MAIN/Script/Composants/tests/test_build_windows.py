import io
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from scripts import build_windows


class BuildTests(unittest.TestCase):
    def test_missing_and_invalid_executable(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'ORBIT.exe'
            self.assertFalse(build_windows.is_windows_executable(p))
            p.write_bytes(b'MZ')
            self.assertFalse(build_windows.is_windows_executable(p))

    def test_minimal_pe_signature(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'ORBIT.exe'
            data=bytearray(132)
            data[:2]=b'MZ'; struct.pack_into('<I', data, 60, 128); data[128:]=b'PE\0\0'
            p.write_bytes(data)
            self.assertTrue(build_windows.is_windows_executable(p))
            data[128:]=b'fake'; p.write_bytes(data)
            self.assertFalse(build_windows.is_windows_executable(p))

    def test_stage_captures_output_and_failure(self):
        log=io.StringIO()
        with self.assertRaisesRegex(RuntimeError,'code de sortie 7'):
            build_windows.run_stage('Test simulé',[sys.executable,'-c',"print('échec simulé'); raise SystemExit(7)"],log)
        self.assertIn('échec simulé',log.getvalue())

    def test_successful_stage(self):
        log=io.StringIO()
        build_windows.run_stage('Test réussi',[sys.executable,'-c',"print('OK')"],log)
        self.assertIn('OK',log.getvalue())

    def test_hash_matches_known_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'demo'; p.write_bytes(b'abc')
            self.assertEqual(build_windows.executable_sha256(p),'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad')

    def test_selftest_gate_refuses_nonzero_and_timeout(self):
        from unittest.mock import patch
        import subprocess
        log=io.StringIO()
        with patch.object(build_windows.subprocess,'run',return_value=subprocess.CompletedProcess([],1,b'')):
            with self.assertRaisesRegex(RuntimeError,'Autotest EXE échoué'):
                build_windows.run_selftest('candidate.exe',log)
        with patch.object(build_windows.subprocess,'run',side_effect=subprocess.TimeoutExpired([],1)):
            with self.assertRaisesRegex(RuntimeError,'délai dépassé'):
                build_windows.run_selftest('candidate.exe',log)

    def test_selftest_requires_positive_report(self):
        from unittest.mock import patch
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            candidate=Path(tmp)/'ORBIT.exe'; log=io.StringIO()
            with patch.object(build_windows.subprocess,'run',return_value=subprocess.CompletedProcess([],0,b'')):
                with self.assertRaisesRegex(RuntimeError,'Rapport positif'):
                    build_windows.run_selftest(candidate,log)
                candidate.with_suffix('.selftest.txt').write_text('Autotest terminé : code 0',encoding='utf-8')
                build_windows.run_selftest(candidate,log)

    def test_isolated_workspaces_do_not_remove_previous_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            first=build_windows.new_workspace(root)
            pkg=first/'work'/'ORBIT.pkg'; pkg.write_bytes(b'old')
            second=build_windows.new_workspace(root)
            self.assertNotEqual(first,second)
            self.assertEqual(pkg.read_bytes(),b'old')
            for name in ('spec','work','dist','cache'):
                self.assertTrue((second/name).is_dir())
                self.assertEqual(list((second/name).iterdir()),[])

    def test_real_second_process_cannot_enter_build_lock(self):
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            log=root/'BUILD_LOG.txt'; log.write_text('first process',encoding='utf-8')
            script='from scripts.build_windows import main; from pathlib import Path; import sys; sys.exit(main(Path(sys.argv[1])))'
            with build_windows.build_lock(root):
                result=subprocess.run([sys.executable,'-c',script,str(root)],cwd=build_windows.ROOT,capture_output=True,timeout=10)
                self.assertEqual(result.returncode,1)
                self.assertIn(b'verrou de compilation occup',result.stderr)
                self.assertEqual(log.read_text(encoding='utf-8'),'first process')
            with build_windows.build_lock(root): pass

    def test_build_lock_releases_after_exception(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with self.assertRaisesRegex(ValueError,'simulated'):
                with build_windows.build_lock(root): raise ValueError('simulated')
            with build_windows.build_lock(root): pass

    def test_stage_accepts_private_cache_environment(self):
        log=io.StringIO()
        build_windows.run_stage('Cache test',[sys.executable,'-c',"import os; print(os.environ['PYINSTALLER_CONFIG_DIR'])"],log,extra_env={'PYINSTALLER_CONFIG_DIR':'test-private-cache'})
        self.assertIn('test-private-cache',log.getvalue())

    def test_windows_build_evidence_is_anonymized(self):
        from scripts.odk_core.report import safe_evidence
        raw="PermissionError: [WinError 32] private: 'C:\\\\Users\\\\SECRET\\\\ORBIT.pkg'\nFileNotFoundError: [WinError 2] private: 'C:\\\\Users\\\\SECRET\\\\base_library.zip'\n"
        result=safe_evidence('build',raw)
        self.assertEqual(result['windows_error_codes'],[2,32])
        self.assertEqual(result['build_artifacts'],['ORBIT.pkg','base_library.zip'])
        self.assertNotIn('SECRET',str(result))

    def test_setup_report_counts_only_prebuild_tests(self):
        from scripts.odk_core.report import parse_metrics
        raw='=== Tests automatisés ===\nRan 295 tests in 13.344s\n\nOK (skipped=2)\n=== Compilation PyInstaller ===\nRan 2 tests in 1.0s\nOK\n'
        self.assertEqual(parse_metrics('build',raw),{'tests':295,'skipped':2})
        self.assertEqual(parse_metrics('build','Ran 2 tests in 1.0s\nOK\n'),{})
