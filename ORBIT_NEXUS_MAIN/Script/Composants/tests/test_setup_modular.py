import io
import json
import subprocess
import zipfile
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from scripts import setup_modular as m
from scripts.rd_modulaire import bootstrap, payload
from scripts.odk_core.build_progress import BuildProgress
from orbit.core import storage


class ModularSetupTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)/'ORBIT essai é'; self.root.mkdir()
        (self.root/'app.py').write_text('import math\nvalue=1\n')
        (self.root/'requirements.txt').write_text('')
        (self.root/'orbit').mkdir(); (self.root/'orbit'/'__init__.py').write_text('')
        (self.root/'orbit'/'assets').mkdir(); (self.root/'orbit'/'assets'/'orbit.ico').write_bytes(b'icon')
        folder=self.root/'scripts'/'rd_modulaire'; folder.mkdir(parents=True)
        for name in ('bootstrap.py','payload.py','runtime.spec'):
            (folder/name).write_text('pass')
        self.legacy=self.root/'ORBIT.exe'; self.legacy.write_bytes(b'old exe')
        self.dest=self.root/m.RUNTIME
        self.prepare=Mock(return_value='python'); self.qualify=Mock(return_value={'tests':27,'skipped':0})
        self.source=Mock(); self.probe=Mock(); self.builder=Mock(side_effect=self.fake_build)

    def fake_build(self,root,python,work,log,wanted):
        candidate=work/'native'; candidate.mkdir()
        data=bytearray(132); data[:2]=b'MZ'; struct.pack_into('<I',data,60,128); data[128:]=b'PE\x00\x00'
        (candidate/m.EXE).write_bytes(data)
        (candidate/'_internal').mkdir(); (candidate/'_internal'/'python.dll').write_bytes(b'fixture')
        (candidate/payload.RUNTIME).write_bytes(payload.canonical(m.runtime_manifest(candidate,wanted)))
        return candidate

    def run_setup(self, **kw):
        options=dict(build_fn=self.builder,prepare_fn=self.prepare,qualify_fn=self.qualify,
                     source_fn=self.source,probe_fn=self.probe)
        options.update(kw)
        return m.deploy(self.root,io.StringIO(),BuildProgress(),**options)

    def active(self): return payload.resolve(self.dest).name
    def change_code(self): (self.root/'app.py').write_text('import math\nvalue=2\n')

    def test_install_only_no_full_tests_and_not_exportable(self):
        data=self.run_setup(install_only=True)
        self.assertEqual(data['tests_executed'],0)
        self.assertIsNone(data['qualified_tests'])
        self.assertEqual(data['qualification_origin'],'installation_only')
        self.qualify.assert_not_called(); self.source.assert_not_called()
        self.probe.assert_called_once()
        wanted=m.identity(self.root)
        self.assertIsNone(m.load_receipt(self.dest/m.RECEIPT,wanted))
        self.assertIsNotNone(m.load_install_receipt(self.dest/m.RECEIPT,wanted))
        with self.assertRaises(ValueError): m.export_qualification(self.root)
        with self.assertRaises(ValueError): m.export_runtime(self.root)

    def test_install_only_update_no_python_or_build_or_suite(self):
        old=self.run_setup(install_only=True)['payload_id']; self.change_code()
        self.prepare.reset_mock(); self.builder.reset_mock(); self.probe.reset_mock()
        data=self.run_setup(install_only=True)
        self.assertNotEqual(data['payload_id'],old)
        self.prepare.assert_not_called(); self.builder.assert_not_called()
        self.qualify.assert_not_called(); self.source.assert_not_called(); self.probe.assert_called_once()
        self.assertEqual(self.active(),data['payload_id'])

    def test_install_only_probe_failure_preserves_previous_payload(self):
        old=self.run_setup(install_only=True)['payload_id']; self.change_code()
        self.probe.side_effect=RuntimeError('native failed')
        with self.assertRaises(RuntimeError): self.run_setup(install_only=True)
        self.assertEqual(self.active(),old)

    def test_install_only_can_be_qualified_later(self):
        self.run_setup(install_only=True)
        data=self.run_setup()
        self.assertEqual(data['tests_executed'],27)
        self.assertIsNotNone(m.load_receipt(self.dest/m.RECEIPT,m.identity(self.root)))

    def test_cold_then_warm_skips_only_exact_qualification(self):
        first=self.run_setup(); self.assertEqual(first['mode'],'runtime_build'); self.assertEqual(first['tests_executed'],27)
        second=self.run_setup(); self.assertEqual(second['mode'],'modular_update'); self.assertEqual(second['tests_executed'],0)
        self.assertEqual(first['runtime_sha256'],second['runtime_sha256']); self.assertEqual(first['payload_id'],self.active())
        self.builder.assert_called_once(); self.prepare.assert_called_once(); self.qualify.assert_called_once(); self.source.assert_called_once()
        self.assertEqual(self.probe.call_count,2); self.assertEqual(self.legacy.read_bytes(),b'old exe')

    def test_changed_source_requires_full_gates_but_no_packaging(self):
        old=self.run_setup()['payload_id']; self.change_code(); data=self.run_setup()
        self.assertTrue(data['runtime_reused']); self.assertFalse(data['qualification_reused']); self.assertEqual(data['tests_executed'],27)
        self.builder.assert_called_once(); self.assertEqual(self.qualify.call_count,2); self.assertNotEqual(old,self.active())

    def test_trusted_producer_requires_exact_receipt_and_probe(self):
        self.run_setup(); self.change_code(); wanted=m.identity(self.root)
        (self.root/m.EXPORT).write_bytes(payload.canonical(m.receipt_for(wanted,{'tests':27,'skipped':0})))
        data=self.run_setup(trusted=True)
        self.assertEqual(data['qualification_origin'],'trusted_producer'); self.assertEqual(data['tests_executed'],0)
        self.qualify.assert_called_once(); self.assertEqual(self.probe.call_count,2)
        (self.root/'app.py').write_text('import math\nvalue=3\n')
        with self.assertRaises(ValueError): self.run_setup(trusted=True)

    def test_untrusted_receipt_ignored(self):
        self.run_setup(); self.change_code()
        (self.root/m.EXPORT).write_bytes(payload.canonical(m.receipt_for(m.identity(self.root),{'tests':27})))
        self.assertEqual(self.run_setup()['tests_executed'],27)

    def test_failed_probe_preserves_pointer_and_legacy(self):
        old=self.run_setup()['payload_id']; self.change_code(); self.probe.side_effect=RuntimeError('native failed')
        with self.assertRaises(RuntimeError): self.run_setup()
        self.assertEqual(self.active(),old); self.assertEqual(self.legacy.read_bytes(),b'old exe')
        self.assertFalse(m.load_receipt(self.dest/m.RECEIPT,m.identity(self.root)))

    def test_cold_failed_probe_no_runtime(self):
        self.probe.side_effect=RuntimeError('native failed')
        with self.assertRaises(RuntimeError): self.run_setup()
        self.assertFalse(self.dest.exists()); self.assertEqual(self.legacy.read_bytes(),b'old exe')

    def test_new_import_refuses_existing_runtime(self):
        old=self.run_setup()['payload_id']; (self.root/'app.py').write_text('import math,json\n')
        with self.assertRaises(ValueError): self.run_setup()
        self.assertEqual(self.active(),old); self.builder.assert_called_once()

    def test_modified_harness_runs_full_gates(self):
        self.run_setup(); (self.root/'scripts'/'other.py').write_text('pass')
        self.assertEqual(self.run_setup()['tests_executed'],27); self.builder.assert_called_once()

    def test_runtime_tamper_refused_before_probe(self):
        self.run_setup(); (self.dest/'_internal'/'python.dll').write_bytes(b'tamper')
        with self.assertRaises(ValueError): self.run_setup()
        self.probe.assert_called_once()

    def test_unknown_root_dll_refused(self):
        self.run_setup(); (self.dest/'extra.dll').write_bytes(b'tamper')
        with self.assertRaises(ValueError): self.run_setup()
        self.probe.assert_called_once()

    def test_mutation_during_probe_does_not_activate(self):
        old=self.run_setup()['payload_id']; self.change_code()
        def alter(*args): (self.root/'scripts'/'late.py').write_text('pass')
        self.probe.side_effect=alter
        with self.assertRaises(ValueError): self.run_setup()
        self.assertEqual(self.active(),old)

    def test_export_requires_current_qualification(self):
        self.run_setup(); m.export_qualification(self.root)
        self.assertTrue(m.matching_receipt(json.loads((self.root/m.EXPORT).read_text()),m.identity(self.root)))
        self.change_code()
        with self.assertRaises(ValueError): m.export_qualification(self.root)

    def test_launch_resolves_active_payload_and_candidate_only(self):
        pid=self.run_setup()['payload_id']
        self.assertEqual(bootstrap.invocation(self.dest,[]),(payload.resolve(self.dest),[]))
        report=self.root/'report.txt'
        self.assertEqual(bootstrap.invocation(self.dest,['--rd-payload',pid,'--selftest',str(report)])[1],['--selftest',str(report)])
        with self.assertRaises(ValueError): bootstrap.invocation(self.dest,['--rd-payload',pid])
        report.touch()
        with self.assertRaises(ValueError): bootstrap.invocation(self.dest,['--rd-payload',pid,'--selftest',str(report)])

    def test_storage_root_keeps_parent_exclusion(self):
        with patch.object(sys,'frozen',True,create=True),patch.object(sys,'executable',str(self.dest/m.EXE)),patch.object(sys,'_orbit_program_root',str(self.root),create=True):
            self.assertEqual(storage.program_directory(),self.root.resolve())
        with patch.object(sys,'frozen',True,create=True),patch.object(sys,'executable',str(self.root/'ORBIT.exe')),patch.object(sys,'_orbit_program_root','forged',create=True):
            self.assertEqual(storage.program_directory(),self.root.resolve())

    def test_suite_summary_requires_known_skips(self):
        self.assertEqual(m.suite_counts('Ran 27 tests in 0.1s\n\nOK\n'),{'tests':27})
        raw='test_source_links_refused (tests.test_details.DetailImports.test_source_links_refused) ... skipped reason\nRan 27 tests in 0.1s\n\nOK (skipped=1)\n'
        self.assertEqual(m.suite_counts(raw),{'tests':27,'skipped':1})
        with self.assertRaises(RuntimeError): m.suite_counts(raw.replace('test_source_links_refused','test_unknown'))
        with self.assertRaises(RuntimeError): m.suite_counts('Ran 27 tests in 0.1s\n\nOK (expected failures=1)\n')

    def test_receipt_rejects_malformed_numbers(self):
        wanted=m.identity(self.root); record=m.receipt_for(wanted,{'tests':27,'skipped':0})
        for bad in [True,-1,0,'27']:
            self.assertFalse(m.matching_receipt(dict(record,tests=bad),wanted))

    def test_portable_export_contains_only_active_payload_and_runtime(self):
        old=self.run_setup()['payload_id']; self.change_code(); new=self.run_setup()['payload_id']
        (self.root/'LANCER.bat').write_text('@echo off')
        (self.root/'secret.db').write_bytes(b'private')
        archive=m.export_runtime(self.root)
        with zipfile.ZipFile(archive) as z:
            self.assertIsNone(z.testzip())
            self.assertIn('LANCER.bat',z.namelist())
            self.assertIn(m.RUNTIME+'/'+m.EXE,z.namelist())
            self.assertTrue(any(new in name for name in z.namelist()))
            self.assertFalse(any(old in name or name.endswith('.db') or name.endswith('.log') for name in z.namelist()))
        (self.root/'app.py').write_text('import math\nvalue=3\n')
        with self.assertRaises(ValueError): m.export_runtime(self.root)

    def test_bootstrap_executes_active_fixture_in_subprocess(self):
        # Exercise actual dispatch, not the Windows bootloader or real Qt.
        (self.root/'app.py').write_text('import sys\nprint("ACTIVE:", sys.argv[0])\n')
        self.run_setup()
        code='from scripts.rd_modulaire import bootstrap; import sys; from pathlib import Path; bootstrap.launch(Path(sys.argv[1]), [])'
        result=subprocess.run([sys.executable,'-c',code,str(self.dest)],cwd=m.ROOT,capture_output=True,text=True,timeout=10)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn('ACTIVE:',result.stdout)
        self.assertIn(self.active(),result.stdout)

    def test_source_probe_failure_prevents_runtime_build(self):
        self.source.side_effect=RuntimeError('source failure')
        with self.assertRaises(RuntimeError): self.run_setup()
        self.builder.assert_not_called(); self.assertFalse(self.dest.exists())

    def test_runtime_mutation_during_probe_preserves_pointer(self):
        old=self.run_setup()['payload_id']; self.change_code()
        def alter(*args): (self.dest/'_internal'/'python.dll').write_bytes(b'modified')
        self.probe.side_effect=alter
        with self.assertRaises(ValueError): self.run_setup()
        self.assertEqual(self.active(),old)
