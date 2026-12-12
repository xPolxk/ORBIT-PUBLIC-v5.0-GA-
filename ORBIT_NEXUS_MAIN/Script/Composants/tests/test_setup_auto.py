"""Exercise real routing, files and locks with fake native Windows artifacts."""
import contextlib
import io
import json
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch
from scripts import setup_auto as a, setup_modular as m, prebuilt_bundle as p, build_windows as b
from scripts.odk_core.report import atomic_json, source_hash, harness_hash, file_hash
from scripts.odk_core.build_progress import BuildProgress
from scripts.rd_modulaire import payload


def pe(tag=b''):
    data=bytearray(132); data[:2]=b'MZ'; struct.pack_into('<I',data,60,128); data[128:]=b'PE\x00\x00'; return bytes(data)+tag


def fixture(root):
    root.mkdir(exist_ok=True)
    (root/'app.py').write_text('import math\nvalue=1\n')
    (root/'requirements.txt').write_text('')
    (root/'orbit/assets').mkdir(parents=True)
    (root/'orbit/__init__.py').write_text('')
    (root/'orbit/assets/orbit.ico').write_bytes(b'icon')
    scripts=root/'scripts/rd_modulaire'; scripts.mkdir(parents=True)
    for name in ('bootstrap.py','payload.py','runtime.spec'): (scripts/name).write_text('pass')


def fake_build(root,python,work,log,wanted):
    dest=work/'native'; dest.mkdir(); (dest/m.EXE).write_bytes(pe()); (dest/'_internal').mkdir()
    (dest/'_internal/python.dll').write_bytes(b'fixture')
    atomic_json(dest/payload.RUNTIME,m.runtime_manifest(dest,wanted)); return dest


def deployment(root, **kwargs):
    with contextlib.redirect_stdout(io.StringIO()):
        return m.deploy(root,io.StringIO(),BuildProgress(),build_fn=fake_build,prepare_fn=Mock(return_value='python'),qualify_fn=Mock(return_value={'tests':27,'skipped':0}),source_fn=Mock(),probe_fn=Mock(),**kwargs)


def classic(root):
    exe=root/'ORBIT.exe';exe.write_bytes(pe(b'classic')); s,h=source_hash(root),harness_hash(root); sha=file_hash(exe)
    atomic_json(root/'ODK_RAPPORT_SETUP.json',{'mode':'setup','status':'OK','finished':True,'source_unchanged_during_run':True,'exe_matches_last_setup':True,'report_bundle_ready':True,'source_sha256':s,'test_suite_sha256':h,'exe_sha256':sha,'steps':[{'id':'build','status':'OK','exit_code':0}]})
    atomic_json(root/'.odk-build.json',{'source_sha256':s,'exe_sha256':sha})


class AutoTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup); self.base=Path(t.name); self.root=self.base/'ORBIT essai é'; fixture(self.root)
        self.runner=Mock(side_effect=AssertionError('unexpected build'))
        self.out=contextlib.redirect_stdout(io.StringIO()); self.out.__enter__(); self.addCleanup(self.out.__exit__,None,None,None)

    def run_auto(self, **kw): return a.run(self.root,runner=self.runner,**kw)
    def report(self): return json.loads((self.root/a.REPORT).read_text())
    def mode(self): return (self.root/a.MODE_FILE).read_text().strip()
    def mutate(self): (self.root/'app.py').write_text('import math\nvalue=2\n')
    def child_modular(self,root,route,seed,trusted):
        data=deployment(root,seed=seed,trusted=trusted); atomic_json(root/m.REPORT,{'status':'OK',**data}); return 0

    def test_install_only_route_and_receipt_reuse(self):
        def install(root,route,seed,trusted,install_only=False):
            self.assertTrue(install_only)
            data=deployment(root,install_only=True)
            atomic_json(root/m.REPORT,{'status':'OK',**data}); return 0
        self.runner.side_effect=install
        self.assertEqual(self.run_auto(install_only=True),0)
        self.assertEqual(self.report()['route'],'modular_build')
        self.assertFalse(self.report()['new_qualification'])
        self.runner.reset_mock()
        self.assertEqual(self.run_auto(install_only=True),0)
        self.runner.assert_not_called()
        self.assertEqual(self.report()['route'],'unchanged_modular')
        self.assertEqual(a.choose(self.root),'modular_update')

    def test_tidy_keeps_share_and_preserves_reports(self):
        self.runner.side_effect=self.child_modular
        self.assertEqual(self.run_auto(tidy=True),0)
        folder=self.root/'Rapport ODK'/'SETUP'
        self.assertTrue((folder/a.REPORT).is_file())
        self.assertTrue((folder/m.REPORT).is_file())
        self.assertFalse((self.root/a.REPORT).exists())
        self.assertFalse((self.root/a.SHARE).exists())
        with zipfile.ZipFile(self.root/'Rapport ODK'/'A_TRANSMETTRE.zip') as z:
            self.assertEqual(set(z.namelist()),{a.REPORT,m.REPORT,'RESUME.txt','INSTRUCTIONS_IA.txt'})

    def test_cold_build_modular_and_launch_marker(self):
        self.runner.side_effect=self.child_modular; self.assertEqual(self.run_auto(),0)
        self.assertEqual(self.mode(),'modular'); self.assertEqual(self.report()['route'],'modular_build')
        with zipfile.ZipFile(self.root/a.SHARE) as z: self.assertEqual(set(z.namelist()),{a.REPORT,m.REPORT,'RESUME.txt','INSTRUCTIONS_IA.txt'})

    def test_warm_exact_no_child_no_new_qualification(self):
        deployment(self.root); self.assertEqual(self.run_auto(),0); self.runner.assert_not_called()
        self.assertEqual(self.report()['route'],'unchanged_modular'); self.assertFalse(self.report()['new_qualification'])
        self.assertEqual(self.mode(),'modular')

    def test_warm_classic_exact(self):
        classic(self.root); self.assertEqual(self.run_auto(),0); self.runner.assert_not_called(); self.assertEqual(self.mode(),'classic')

    def test_force_modular_even_if_classic_exact(self):
        classic(self.root); self.assertEqual(a.choose(self.root,force_modular=True),'modular_build')

    def test_source_change_full_gates_but_no_pack(self):
        before=deployment(self.root); self.mutate(); self.runner.side_effect=self.child_modular
        self.assertEqual(self.run_auto(),0); self.assertEqual(self.report()['route'],'modular_update')
        report=json.loads((self.root/m.REPORT).read_text()); self.assertTrue(report['runtime_reused']);self.assertEqual(report['tests_executed'],27); self.assertNotEqual(before['payload_id'],report['payload_id'])

    def test_harness_change_invalidates_receipt(self):
        deployment(self.root); (self.root/'scripts/test.py').write_text('pass')
        self.assertEqual(a.choose(self.root),'modular_update')

    def test_incompatible_runtime_falls_back_to_classic_without_touching_runtime(self):
        deployment(self.root); dest=self.root/m.RUNTIME; old=(dest/payload.POINTER).read_bytes()
        (self.root/'app.py').write_text('import json\n')
        def build(root,route,seed,trusted): classic(root);return 0
        self.runner.side_effect=build; self.assertEqual(self.run_auto(),0); self.assertEqual(self.mode(),'classic'); self.assertEqual(self.report()['route'],'classic_incompatible_runtime');self.assertEqual((dest/payload.POINTER).read_bytes(),old)

    def test_native_tamper_no_fast_path(self):
        deployment(self.root); (self.root/m.RUNTIME/'_internal/python.dll').write_bytes(b'bad')
        self.assertEqual(self.run_auto(),1); self.runner.assert_not_called(); self.assertFalse((self.root/a.MODE_FILE).exists())

    def test_bad_pointer_refused(self):
        deployment(self.root);(self.root/m.RUNTIME/payload.POINTER).write_text('bad')
        self.assertEqual(self.run_auto(),1); self.runner.assert_not_called()

    def test_missing_receipt_forces_qualification(self):
        deployment(self.root); (self.root/m.RUNTIME/m.RECEIPT).unlink(); self.assertEqual(a.choose(self.root),'modular_update')

    def test_child_failure_keeps_previous_selection(self):
        deployment(self.root);a.publish_mode(self.root,'modular');self.mutate(); self.runner.side_effect=None;self.runner.return_value=1
        self.assertEqual(self.run_auto(),1);self.assertEqual(self.mode(),'modular');self.assertEqual(self.runner.call_count,1)

    def test_child_success_without_receipt_is_not_success(self):
        a.publish_mode(self.root,'classic');self.runner.side_effect=None;self.runner.return_value=0
        self.assertEqual(self.run_auto(),1);self.assertEqual(self.mode(),'classic')

    def test_low_disk_blocks_before_child(self):
        with patch.object(a.shutil,'disk_usage',return_value=shutil._ntuple_diskusage(100,99,1)):
            self.assertEqual(self.run_auto(),1)
        self.runner.assert_not_called()

    def test_interruption_preserves_old_mode(self):
        a.publish_mode(self.root,'classic');self.runner.side_effect=KeyboardInterrupt
        self.assertEqual(self.run_auto(),1);self.assertEqual(self.report()['status'],'ANNULE');self.assertEqual(self.mode(),'classic')

    def test_busy_build_does_not_run_child(self):
        with b.build_lock(self.root): self.assertEqual(self.run_auto(),1)
        self.runner.assert_not_called()

    def test_busy_auto_does_not_overwrite_report(self):
        (self.root/a.REPORT).write_text('old')
        with b.build_lock(self.root,filename='.orbit-setup-auto.lock'):
            with self.assertRaises(RuntimeError): self.run_auto()
        self.assertEqual((self.root/a.REPORT).read_text(),'old')

    def test_failure_does_not_attach_stale_evidence(self):
        atomic_json(self.root/m.REPORT,{'old':True}); self.runner.side_effect=None;self.runner.return_value=1
        self.assertEqual(self.run_auto(),1)
        with zipfile.ZipFile(self.root/a.SHARE) as z:self.assertEqual(set(z.namelist()),{a.REPORT,'RESUME.txt','INSTRUCTIONS_IA.txt'})

    def test_failure_attaches_fresh_evidence(self):
        def fail(root,*_): atomic_json(root/m.REPORT,{'status':'ECHEC','fresh':True});return 1
        self.runner.side_effect=fail;self.assertEqual(self.run_auto(),1)
        with zipfile.ZipFile(self.root/a.SHARE) as z:self.assertIn(m.REPORT,z.namelist())

    def test_precompiled_never_automatically_trusted(self):
        (self.root/p.ARCHIVE).write_bytes(b'archive'); self.assertEqual(a.choose(self.root),'modular_build')
        self.assertEqual(a.choose(self.root,precompiled=True),'precompiled')

    def test_trusted_receipt_exact_only(self):
        deployment(self.root);self.mutate();self.assertEqual(self.run_auto(trusted=True),1);self.runner.assert_not_called()
        atomic_json(self.root/m.EXPORT,m.receipt_for(m.identity(self.root),{'tests':27,'skipped':0}));self.runner.side_effect=self.child_modular
        self.assertEqual(self.run_auto(trusted=True),0);self.assertEqual(json.loads((self.root/m.REPORT).read_text())['tests_executed'],0)

    def test_seed_only_native_no_old_payload_or_receipt(self):
        donor=self.base/'donor';fixture(donor);deployment(donor);seed=donor/m.RUNTIME
        self.runner.side_effect=self.child_modular;self.mutate();self.assertEqual(self.run_auto(seed=seed),0)
        result=json.loads((self.root/m.REPORT).read_text());self.assertEqual(result['mode'],'runtime_import');self.assertEqual(result['tests_executed'],27)
        self.assertNotEqual(payload.resolve(seed).name,payload.resolve(self.root/m.RUNTIME).name)
        self.assertEqual(len(list((self.root/m.RUNTIME/payload.PAYLOADS).iterdir())),1)

    def test_seed_tamper_blocks_before_child(self):
        donor=self.base/'donor';fixture(donor);deployment(donor);seed=donor/m.RUNTIME;(seed/'_internal/python.dll').write_bytes(b'bad')
        self.assertEqual(self.run_auto(seed=seed),1);self.runner.assert_not_called()

    def test_recheck_forces_native_child(self):
        deployment(self.root);self.runner.side_effect=self.child_modular;self.assertEqual(self.run_auto(recheck=True),0)
        self.assertEqual(self.report()['route'],'modular_update')

    def test_deadline_real_process(self):
        log=io.StringIO()
        with self.assertRaisesRegex(RuntimeError,'délai dépassé'):
            b.run_stage('Blocage simulé',[sys.executable,'-c','import time; time.sleep(20)'],log,root=self.root,timeout=.2)

    def test_precompiled_receipt_bound_to_binary_and_sources(self):
        data={'format':1,'source_sha256':source_hash(self.root),'test_suite_sha256':harness_hash(self.root),'exe_sha256':__import__('hashlib').sha256(pe()).hexdigest(),'exe_bytes':len(pe()),'qualification':'windows_setup_ok'}
        with zipfile.ZipFile(self.root/p.ARCHIVE,'w') as z:z.writestr('ORBIT.exe',pe());z.writestr('manifest.json',json.dumps(data))
        def install(root,*_):p.install(root,root/p.ARCHIVE,probe=Mock());return 0
        self.runner.side_effect=install;self.assertEqual(self.run_auto(precompiled=True),0);self.assertTrue(p.verified_install(self.root));self.assertEqual(a.choose(self.root),'unchanged_classic')
        (self.root/'ORBIT.exe').write_bytes(pe(b'bad'));self.assertFalse(p.verified_install(self.root))

if __name__=='__main__':unittest.main()
