import json,struct,tempfile,unittest,zipfile
from pathlib import Path
from unittest.mock import Mock,patch
from scripts import prebuilt_bundle as p
from scripts.odk_core.report import file_hash

class PrebuiltTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.root=Path(tmp.name)
        (self.root/'app.py').write_text('pass'); (self.root/'requirements.txt').write_text('')
        self.exe=self.root/'ORBIT.exe'; self.exe.write_bytes(b'old')
        self.new=self.root/'new.exe'; data=bytearray(132); data[:2]=b'MZ'; struct.pack_into('<I',data,60,128); data[128:]=b'PE\x00\x00'; self.new.write_bytes(data)
        source,harness=p.identity(self.root)
        self.manifest={'format':1,'source_sha256':source,'test_suite_sha256':harness,'exe_sha256':file_hash(self.new),'exe_bytes':132,'qualification':'windows_setup_ok'}
        self.archive=self.root/p.ARCHIVE
    def package(self,extra=None,data=None):
        with zipfile.ZipFile(self.archive,'w') as z:
            z.writestr('manifest.json',json.dumps(self.manifest)); z.writestr('ORBIT.exe',self.new.read_bytes() if data is None else data)
            if extra: z.writestr(extra,'unexpected')
    def test_exact_package_only_publishes_after_probe(self):
        self.package()
        def probe(candidate,log): self.assertEqual(self.exe.read_bytes(),b'old'); self.assertEqual(candidate.read_bytes(),self.new.read_bytes())
        self.assertIn('total_s',p.install(self.root,self.archive,probe=probe)); self.assertEqual(self.exe.read_bytes(),self.new.read_bytes())
        self.assertFalse((self.root/'ODK_RAPPORT_SETUP.json').exists())
    def test_modified_revision_or_tests_refused(self):
        self.package(); (self.root/'app.py').write_text('changed')
        with self.assertRaises(ValueError): p.install(self.root,self.archive,probe=Mock())
        self.assertEqual(self.exe.read_bytes(),b'old')
    def test_tampering_and_path_escape_refused(self):
        for extra,data in [(None,b'x'*132),('../escape',None)]:
            self.package(extra,data); probe=Mock()
            with self.assertRaises(ValueError): p.install(self.root,self.archive,probe=probe)
            probe.assert_not_called(); self.assertEqual(self.exe.read_bytes(),b'old')
    def test_failed_probe_preserves_previous(self):
        self.package()
        with self.assertRaises(RuntimeError): p.install(self.root,self.archive,probe=Mock(side_effect=RuntimeError('failed')))
        self.assertEqual(self.exe.read_bytes(),b'old')
    def test_mutation_during_probe_preserves_previous(self):
        self.package()
        def probe(candidate,log): (self.root/'app.py').write_text('changed')
        with self.assertRaises(ValueError): p.install(self.root,self.archive,probe=probe)
        self.assertEqual(self.exe.read_bytes(),b'old')
    def test_export_refuses_unqualified_binary(self):
        with patch.object(p.setup_fast,'verified',return_value=False):
            with self.assertRaises(ValueError): p.export(self.root,self.archive)
        self.assertFalse(self.archive.exists())
    def test_export_roundtrip(self):
        self.exe.write_bytes(self.new.read_bytes())
        with patch.object(p.setup_fast,'verified',return_value=True): p.export(self.root,self.archive)
        candidate=self.root/'copy.exe'; p.read_candidate(self.root,self.archive,candidate)
        self.assertEqual(candidate.read_bytes(),self.new.read_bytes())
