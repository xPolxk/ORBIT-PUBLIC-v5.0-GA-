import json, tempfile, unittest, zipfile, uuid
from pathlib import Path
from orbit.collectors.details import chrome_url, _chrome_title, FULL, PATH
from scripts.public_release.layout import inventory, create_destination, publish_launcher, digest, MANIFEST
from scripts.public_release.privacy_gate import check_report, scan_tree
from scripts.odk_core.bundle import export_bundle, report_folder

class Credentials(unittest.TestCase):
    def test_sensitive_query_dropped_ordinary_retained(self):
        url='https://example.test/films?q=foo&access_token=synthetic&%65mail=fixture%40example.test&code=123&sort=recent#chapter'
        self.assertEqual(chrome_url(url,FULL),'https://example.test/films?q=foo&sort=recent#chapter')
    def test_fragment_path_title_and_userinfo(self):
        self.assertEqual(chrome_url('https://example.test/reset/shortsecret#access_token=fixture',FULL),'https://example.test/reset/[masque]')
        self.assertEqual(chrome_url('https://example.test/account/fixture%40example.test',PATH),'https://example.test/account/[masque]')
        self.assertIsNone(chrome_url('https://person:pass@example.test/',FULL))
        self.assertEqual(_chrome_title('Contact fixture@example.test','example.test',FULL),'example.test')
    def test_encoded_parameters_and_signed_url(self):
        self.assertEqual(chrome_url('https://example.test/a?%2561ccess_token=fixture&X-Amz-Signature=foo&q=ok',FULL),'https://example.test/a?q=ok')
    def test_encoded_redirect_and_normal_fragment(self):
        url='https://example.test/a?next=https%3A%2F%2Fexample.test%2Fcallback%3Faccess_token%3Dfixture&q=ok#chapter'
        self.assertEqual(chrome_url(url,FULL),'https://example.test/a?q=ok#chapter')
    def test_report_rejects_sensitive_strings(self):
        for value in ('fixture@example.test','https://example.test/private','C:\\Users\\Fixture\\data','token=fixture','ghp_'+'a'*36):
            with self.subTest(value=value),self.assertRaises(ValueError): check_report(json.dumps({'message':value}).encode())
    def test_report_accepts_hash_and_source_relative_evidence(self):
        raw=json.dumps({'source_sha256':'a'*64,'frames':[{'file':'orbit/core/storage.py','line':12}]}).encode()
        self.assertIsInstance(check_report(raw),dict)
    def test_distribution_scanner(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);(root/'normal.txt').write_text('Synthetic');(root/'activity.db').write_bytes(b'fake');(root/'unexpected.txt').write_text('ghp_'+'a'*36)
            count,found=scan_tree(root);self.assertEqual(count,3);self.assertEqual(len(found),2)

class PublicLayout(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.base=Path(self.tmp.name);self.source=self.base/'source';self.source.mkdir()
        names=('Setup.exe','ODK/ODK.exe','Script/Launchers/ORBIT.exe','Script/Composants/app.py')
        files={}
        for n in names:
            p=self.source/n;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(n.encode());files[n]={'bytes':p.stat().st_size,'sha256':digest(p)}
        (self.source/MANIFEST).write_text(json.dumps({'format':1,'files':files}))
    def test_copy_only_manifest_files_and_layout(self):
        (self.source/'personal.db').write_bytes(b'private');dest=self.base/'dest';create_destination(self.source,dest)
        self.assertFalse((dest/'personal.db').exists());self.assertEqual(inventory(self.source),inventory(dest));self.assertTrue((dest/'ODK/Rapport ODK').is_dir());self.assertFalse((dest/'ORBIT.exe').exists())
    def test_existing_folder_and_tampering_refused(self):
        dest=self.base/'dest';dest.mkdir()
        with self.assertRaises(ValueError):create_destination(self.source,dest)
        (self.source/'Setup.exe').write_bytes(b'modified')
        with self.assertRaises(ValueError):inventory(self.source)
    def test_publish_only_after_backend_and_no_overwrite(self):
        with self.assertRaises(FileNotFoundError):publish_launcher(self.source)
        internal=self.source/'Script/Composants/ORBIT.exe';internal.write_bytes(b'fixture');target=publish_launcher(self.source);self.assertTrue(target.is_file());self.assertEqual(publish_launcher(self.source),target)
        target.write_bytes(b'another');self.assertRaises(ValueError,publish_launcher,self.source);self.assertEqual(target.read_bytes(),b'another')
    def test_report_folder_and_instructions(self):
        root=self.source/'Script/Composants';folder=self.source/'ODK/Rapport ODK';folder.mkdir()
        self.assertEqual(report_folder(root),folder)
        report={'run_id':str(uuid.uuid4()),'finished':True,'steps':[],'status':'OK'}
        export_bundle(root,report)
        with zipfile.ZipFile(folder/'A_TRANSMETTRE.zip') as z:self.assertTrue({'RESUME.txt','INSTRUCTIONS_IA.txt','ODK_RAPPORT.json'}<=set(z.namelist()))
    def test_report_refuses_private_export(self):
        root=self.source/'Script/Composants';folder=self.source/'ODK/Rapport ODK';folder.mkdir()
        report={'run_id':str(uuid.uuid4()),'finished':True,'steps':[],'status':'OK','unexpected':'fixture@example.test'}
        with self.assertRaises(ValueError):export_bundle(root,report)
        self.assertFalse((folder/'A_TRANSMETTRE.zip').exists())
    def test_backend_failure_does_not_publish_launcher(self):
        from scripts.public_release.setup_gui import install
        with self.assertRaises(RuntimeError):install(self.source,self.source,lambda *a:None,runner=lambda:('ECHEC',1,'local',0))
        self.assertFalse((self.source/'ORBIT.exe').exists())
    def test_backend_success_uses_native_internal_launcher(self):
        from scripts.public_release.setup_gui import install
        def runner():
            (self.source/'Script/Composants/ORBIT.exe').write_bytes(b'fixture');return 'OK',0,'local',0
        dest,exe=install(self.source,self.source,lambda *a:None,runner=runner);self.assertEqual(dest,self.source);self.assertEqual(exe,self.source/'ORBIT.exe')

class StandaloneProduction(unittest.TestCase):
    def test_seed_only_for_fresh_destination(self):
        from scripts.public_release.setup_gui import setup_args
        with tempfile.TemporaryDirectory() as t:
            public=Path(t);root=public/'Script/Composants';root.mkdir(parents=True)
            python=public/'Script/Python/python.exe';python.parent.mkdir();python.touch()
            self.assertIn('--modular',setup_args(public))
            seed=public/'Script/RuntimeSeed';seed.mkdir()
            from scripts.setup_modular import EXE
            from scripts.rd_modulaire import payload
            (public/MANIFEST).write_text(json.dumps({'files':{}}))
            with self.assertRaises(ValueError):setup_args(public)
            (public/MANIFEST).write_text(json.dumps({'files':{'Script/RuntimeSeed/'+EXE:{},'Script/RuntimeSeed/'+payload.RUNTIME:{}}}))
            args=setup_args(public);self.assertIn('--reuse-runtime',args);self.assertIn(str(seed),args);self.assertNotIn('--modular',args)
            (root/'ORBIT_RUNTIME').mkdir();self.assertIn('--modular',setup_args(public));self.assertNotIn('--reuse-runtime',setup_args(public))
    def test_pip_environment_isolated_and_offline(self):
        from scripts.public_release.setup_gui import backend_env
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as t, patch.dict('os.environ',{'PIP_INDEX_URL':'fixture','PIP_EXTRA_INDEX_URL':'fixture','PIP_FIND_LINKS':'fixture','PIP_NO_INDEX':'false','PIP_CONSTRAINT':'fixture','PYTHONPATH':'fixture','PYTHONHOME':'fixture'}):
            public=Path(t);wheels=public/'Script/Wheels';wheels.mkdir(parents=True)
            env=backend_env(public);self.assertEqual(env['PIP_NO_INDEX'],'1');self.assertEqual(env['PIP_FIND_LINKS'],wheels.resolve().as_uri())
            for k in ('PIP_INDEX_URL','PIP_EXTRA_INDEX_URL','PIP_CONSTRAINT','PYTHONPATH','PYTHONHOME'):self.assertNotIn(k,env)
            wheels.rmdir();self.assertNotIn('PIP_NO_INDEX',backend_env(public))
    def test_copy_python_excludes_user_packages_and_cache(self):
        from scripts.public_release.standalone import copy_python
        with tempfile.TemporaryDirectory() as t:
            home=Path(t)/'home';home.mkdir();dest=Path(t)/'dest'
            for name in ('python.exe','pythonw.exe','python313.dll','LICENSE.txt','DLLs/_tkinter.pyd','Lib/tkinter/__init__.py','Lib/venv/__init__.py','Lib/ensurepip/__init__.py','Lib/ensurepip/_bundled/pip-fixture.whl','tcl/tcl8.6/init.tcl','Lib/site-packages/private.py','Lib/sitecustomize.py','Lib/__pycache__/private.pyc','private.txt'):
                p=home/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_text('fixture')
            copy_python(home,dest)
            self.assertTrue((dest/'Lib/ensurepip/_bundled/pip-fixture.whl').is_file());self.assertTrue((dest/'tcl/tcl8.6/init.tcl').is_file())
            for name in ('Lib/site-packages/private.py','Lib/sitecustomize.py','Lib/__pycache__/private.pyc','private.txt'):self.assertFalse((dest/name).exists())
    def test_copy_python_refuses_virtualenv(self):
        from scripts.public_release.standalone import copy_python
        with tempfile.TemporaryDirectory() as t:
            home=Path(t)/'home';home.mkdir();(home/'pyvenv.cfg').touch()
            with self.assertRaises(ValueError):copy_python(home,Path(t)/'dest')
    def test_standalone_manifest_covers_new_files_and_tampering(self):
        from scripts.public_release.standalone import append_inventory
        with tempfile.TemporaryDirectory() as t:
            public=Path(t);files={}
            for name in ('Setup.exe','ODK/ODK.exe','Script/Launchers/ORBIT.exe','Script/Launchers/Splash.exe','Script/Composants/app.py'):
                p=public/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_text('fixture');files[name]={'bytes':p.stat().st_size,'sha256':digest(p)}
            wheel=public/'Script/Wheels/fixture.whl';wheel.parent.mkdir();wheel.write_text('wheel')
            append_inventory(public,files,('Script/Wheels',));self.assertIn('Script/Wheels/fixture.whl',inventory(public))
            wheel.write_text('tampered');self.assertRaises(ValueError,inventory,public)
