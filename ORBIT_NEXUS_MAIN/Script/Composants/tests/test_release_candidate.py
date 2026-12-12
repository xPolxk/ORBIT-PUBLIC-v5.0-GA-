"""Exercise the complete publication gate with synthetic runtime and injected probe."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from scripts import release_candidate as release, setup_modular as modular
from scripts import verify_portable_start as portable
from scripts.odk_core.report import file_hash


class ReleaseCandidateTests(unittest.TestCase):
    def setUp(self):
        from tests.test_bis9_consolidation import RuntimeEvidence
        from tests.test_setup_auto import deployment
        f=RuntimeEvidence(); f.setUp(); self.addCleanup(f.doCleanups); f.kit(); deployment(f.root)
        self.root=f.root
        auth=patch.object(modular,'authorize_odk_export',return_value={}); auth.start(); self.addCleanup(auth.stop)

    def probe(self, root, path, *, include_odk):
        with TemporaryDirectory() as t:
            evidence=portable.inspect_candidate(root,path,Path(t),include_odk=include_odk)
        evidence.update(native_probe_ok=True,native_exit_code=0,windows_native=True,reduced_path=True,staging_unchanged=True)
        return evidence

    def report(self):
        return json.loads((self.root/'Rapport ODK'/release.REPORT).read_text())

    def outputs(self):
        return list(self.root.glob('ORBIT_PORTABLE_VERIFIE_*.zip'))

    def test_exact_verified_publication(self):
        path=release.publish(self.root,{},probe=self.probe)
        self.assertEqual(self.outputs(),[path]); r=self.report()
        self.assertEqual(r['status'],'OK_CANDIDAT'); self.assertEqual(r['archive_sha256'],file_hash(path)); self.assertIn(r['archive_sha256'][:16],path.name)
        self.assertFalse(r['physical_python_absence_certified'])
        self.assertFalse(list(self.root.glob('.orbit-release-*')))

    def test_failed_probe_publishes_nothing(self):
        def fail(*a,**k): raise OSError('private local path')
        with self.assertRaises(OSError): release.publish(self.root,{},probe=fail)
        self.assertEqual(self.outputs(),[]); self.assertFalse(self.report()['published']); self.assertEqual(self.report()['stage'],'native_probe')
        self.assertNotIn('private local path',str(self.report()))

    def test_missing_native_evidence_rejected(self):
        def fail(*a,**k): return dict(self.probe(*a,**k),windows_native=False)
        with self.assertRaises(ValueError): release.publish(self.root,{},probe=fail)
        self.assertEqual(self.outputs(),[])

    def test_archive_modified_after_probe_rejected(self):
        def tamper(root,path,**kwargs):
            proof=self.probe(root,path,**kwargs)
            with path.open('ab') as out: out.write(b'tamper')
            return proof
        with self.assertRaises(ValueError): release.publish(self.root,{},probe=tamper)
        self.assertEqual(self.outputs(),[])

    def test_wrong_payload_rejected(self):
        def fail(*a,**k): return dict(self.probe(*a,**k),payload_id='0'*64)
        with self.assertRaises(ValueError): release.publish(self.root,{},probe=fail)
        self.assertEqual(self.outputs(),[])

    def test_qualification_rejected_before_probe(self):
        modular.authorize_odk_export.side_effect=ValueError('bad qualification')
        with self.assertRaises(ValueError): release.publish(self.root,{},probe=self.probe)
        self.assertEqual(self.outputs(),[]); self.assertEqual(self.report()['stage'],'qualification')

    def test_staging_refuses_existing_file(self):
        path=self.root/'candidate.zip'; path.write_bytes(b'old')
        with self.assertRaises(ValueError): modular.export_runtime(self.root,output=path)
        self.assertEqual(path.read_bytes(),b'old')

    def test_old_output_not_overwritten_on_failure(self):
        path=release.publish(self.root,{},probe=self.probe); before=file_hash(path)
        with self.assertRaises(ValueError): release.publish(self.root,{},probe=lambda *a,**k:{})
        self.assertEqual(file_hash(path),before); self.assertFalse(self.report()['published'])

    def test_missing_post_start_integrity_rejected(self):
        def fail(*a, **k):
            proof = self.probe(*a, **k)
            proof.pop('staging_unchanged')
            return proof
        with self.assertRaises(ValueError): release.publish(self.root,{},probe=fail)
        self.assertEqual(self.outputs(),[])
