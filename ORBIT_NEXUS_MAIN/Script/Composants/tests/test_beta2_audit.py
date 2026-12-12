"""Audit follow-up: build provenance and advisory test counts."""
import json
import tempfile
import unittest
import uuid
from pathlib import Path
from scripts.odk_core.bundle import export_bundle
from scripts.odk_core.config import SETUP_REPORT
from scripts import qualify_rc


class SetupEvidenceTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.full=dict(run_id=str(uuid.uuid4()), finished=True, mode='complet', status='PARTIEL', steps=[], orbit_version='4.0.0-beta2', odk_version='1.2.2', source_sha256='a'*64, test_suite_sha256='b'*64, exe_sha256='c'*64)
        self.setup=dict(self.full,run_id=str(uuid.uuid4()),mode='setup',status='OK')
    def write(self, proof):
        (self.root/SETUP_REPORT).write_text(json.dumps(proof),encoding='utf-8')
    def test_setup_survives_multiple_complete_runs(self):
        self.write(self.setup)
        for _ in range(2):
            self.full['run_id']=str(uuid.uuid4())
            target=export_bundle(self.root,self.full)
            self.assertEqual(json.loads((target/SETUP_REPORT).read_text()),self.setup)
    def test_no_stale_setup_export(self):
        for key in ('orbit_version','odk_version','source_sha256','test_suite_sha256','exe_sha256'):
            with self.subTest(key=key):
                self.write(dict(self.setup,**{key:'old'}))
                self.full['run_id']=str(uuid.uuid4())
                self.assertFalse((export_bundle(self.root,self.full)/SETUP_REPORT).exists())
    def test_incomplete_or_wrong_mode_not_exported(self):
        for change in ({'status':'ECHEC'},{'finished':False},{'mode':'complet'}):
            self.write(dict(self.setup,**change)); self.full['run_id']=str(uuid.uuid4())
            self.assertFalse((export_bundle(self.root,self.full)/SETUP_REPORT).exists())
    def test_manifest_not_bound_to_old_rc(self):
        self.assertEqual(qualify_rc.MANIFEST.name,'QUALIFICATION_MANIFEST.json')


class ThreadErrorModeTests(unittest.TestCase):
    class Kernel:
        def __init__(self): self.mode=2; self.calls=[]; self.allow=True
        def GetThreadErrorMode(self): return self.mode
        def SetThreadErrorMode(self,mode,old):
            self.calls.append(mode)
            if not self.allow: return 0
            if old is not None: old._obj.value=self.mode
            self.mode=mode; return 1
    def test_preserve_flags_and_restore_even_on_exception(self):
        from orbit.core.native_io import quiet_disk_errors, FLAGS
        k=self.Kernel()
        with self.assertRaisesRegex(ValueError,'fixture'):
            with quiet_disk_errors(k):
                self.assertEqual(k.mode,2|FLAGS)
                raise ValueError('fixture')
        self.assertEqual(k.calls,[2|FLAGS,2]); self.assertEqual(k.mode,2)
    def test_denial_never_enters_disk_operation(self):
        from orbit.core.native_io import quiet_disk_errors
        k=self.Kernel(); k.allow=False
        with self.assertRaises(OSError):
            with quiet_disk_errors(k): self.fail('unexpected disk call')
    def test_lane_health_has_no_private_details(self):
        from orbit.core.com_lane import ReadLane
        import threading
        gate=threading.Event(); lane=ReadLane()
        try:
            self.assertEqual(lane.read(lambda: gate.wait(2),.01).state,'timeout')
            self.assertEqual(lane.snapshot(),{'active':1,'quarantined':0})
        finally: gate.set()

    def test_drive_types_refused_before_metadata(self):
        from orbit.collectors.explorer_preview import _check_drive_type
        from unittest.mock import Mock
        k=Mock()
        for code in (0,1,4,5):
            k.GetDriveTypeW.return_value=code
            with self.assertRaises(ValueError): _check_drive_type(r'D:\sample',k)
        for code in (2,3,6):
            k.GetDriveTypeW.return_value=code
            _check_drive_type(r'D:\sample',k)
        k.reset_mock()
        with self.assertRaises(ValueError): _check_drive_type(r'\\server\share\sample',k)
        k.GetDriveTypeW.assert_not_called()

    def test_health_text_no_path(self):
        from orbit.core.com_lane import health_text
        result=health_text()
        self.assertIn('en quarantaine',result)
        self.assertIn('Raccourcis',result)
        self.assertIn('Explorateur',result)
