import json
import tempfile
import unittest
import uuid
from pathlib import Path
from scripts.odk_core.bundle import export_bundle, FOLDER, build_summary, bundle_path

class BundleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.report={'run_id':str(uuid.uuid4()),'finished':True,'steps':[],'exe_sha256':'a'*64}

    def test_bundle_contains_current_previous_and_safe_summary(self):
        old=dict(self.report,run_id=str(uuid.uuid4()))
        (self.root/'ODK_RAPPORT_PRECEDENT.json').write_text(json.dumps(old))
        raw='=== Autotest EXE : Qt réel hors écran, base temporaire ===\nAutotest EXE : code 0\nSHA-256 : '+'a'*64+'\nREUSSITE : C:\\PRIVATE\\ORBIT.exe\n'
        (self.root/'BUILD_LOG.txt').write_text(raw,encoding='utf-8')
        path=export_bundle(self.root,self.report)
        self.assertEqual(json.loads((path/'ODK_RAPPORT.json').read_text()),self.report)
        self.assertEqual(json.loads((path/'ODK_RAPPORT_PRECEDENT.json').read_text()),old)
        summary=(path/'BUILD_RESUME.json').read_text()
        self.assertNotIn('PRIVATE',summary); self.assertTrue(json.loads(summary)['empreinte_correspond_au_rapport'])
        self.assertEqual((self.root/'BUILD_LOG.txt').read_text(encoding='utf-8'),raw)
        self.assertFalse((path/'BUILD_LOG.txt').exists())

    def test_existing_bundle_never_overwritten(self):
        path=export_bundle(self.root,self.report)
        with self.assertRaises(FileExistsError): export_bundle(self.root,self.report)
        self.assertEqual(json.loads((path/'ODK_RAPPORT.json').read_text()),self.report)

    def test_no_log_or_previous_is_not_fabricated(self):
        path=export_bundle(self.root,self.report)
        self.assertFalse(json.loads((path/'BUILD_RESUME.json').read_text())['disponible'])
        self.assertFalse((path/'ODK_RAPPORT_PRECEDENT.json').exists())

    def test_linked_folder_refused(self):
        dest=self.root/'other'; dest.mkdir()
        try: (self.root/FOLDER).symlink_to(dest,target_is_directory=True)
        except OSError: self.skipTest('Liens symboliques indisponibles')
        with self.assertRaises(OSError): export_bundle(self.root,self.report)
        self.assertEqual(list(dest.iterdir()),[])

    def test_linked_log_refused(self):
        other=self.root/'other'; other.write_text('PRIVATE')
        try: (self.root/'BUILD_LOG.txt').symlink_to(other)
        except OSError: self.skipTest('Liens symboliques indisponibles')
        self.assertFalse(build_summary(self.root,self.report)['disponible'])

    def test_invalid_run_id_rejected(self):
        with self.assertRaises(ValueError): bundle_path(self.root,'../private')

    def test_share_contains_only_allowlisted_reports(self):
        import zipfile
        from scripts.odk_core.bundle import SHARE
        self.report.update(mode='setup',status='OK',exe_matches_last_setup=True)
        (self.root/'secret.db').write_text('private')
        export_bundle(self.root,self.report)
        with zipfile.ZipFile(self.root/FOLDER/SHARE) as z:
            self.assertEqual(set(z.namelist()),{'ODK_RAPPORT.json','ODK_RAPPORT_SETUP.json','BUILD_RESUME.json','RESUME.txt','INSTRUCTIONS_IA.txt'})
            self.assertEqual(json.loads(z.read('ODK_RAPPORT.json')),self.report)

    def test_new_run_invalidates_share_without_removing_run_folder(self):
        from scripts.odk_core.bundle import SHARE, invalidate_share
        old=export_bundle(self.root,self.report)
        invalidate_share(self.root)
        self.assertFalse((self.root/FOLDER/SHARE).exists())
        self.assertTrue(old.is_dir())
        new=dict(self.report,run_id=str(uuid.uuid4()))
        export_bundle(self.root,new)
        import zipfile
        with zipfile.ZipFile(self.root/FOLDER/SHARE) as z:
            self.assertEqual(json.loads(z.read('ODK_RAPPORT.json')),new)

    def test_share_link_not_followed(self):
        from scripts.odk_core.bundle import SHARE, invalidate_share
        folder=self.root/FOLDER; folder.mkdir()
        dest=self.root/'private'; dest.write_text('private')
        try: (folder/SHARE).symlink_to(dest)
        except OSError:
            # This guard is also tested using a non-ordinary directory below.
            (folder/SHARE).mkdir()
        with self.assertRaises(OSError): invalidate_share(self.root)
        self.assertEqual(dest.read_text(),'private')

    def test_unified_archive_has_last_setup_without_private_fields(self):
        import zipfile
        setup=self.root/FOLDER/'SETUP'; setup.mkdir(parents=True)
        (setup/'SETUP_AUTO_REPORT.json').write_text(json.dumps({'route':'modular_update','status':'OK','finished':True,'elapsed_s':4.2,'installation_only':True,'private':'SECRET'}))
        (setup/'MODULAR_LOCAL.log').write_text('SECRET')
        export_bundle(self.root,self.report)
        with zipfile.ZipFile(self.root/FOLDER/'A_TRANSMETTRE.zip') as z:
            self.assertIn('ODK_RAPPORT.json',z.namelist())
            context=json.loads(z.read('DERNIER_SETUP.json'))
            self.assertEqual(context['elapsed_s'],4.2)
            self.assertFalse(context['empreintes_confirmees_par_odk'])
            self.assertNotIn('SECRET',json.dumps(context)); self.assertNotIn('MODULAR_LOCAL.log',z.namelist())
