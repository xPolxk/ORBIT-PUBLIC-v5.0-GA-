"""Portable release and native launcher integrity, no claim of native execution."""
from pathlib import Path
from tempfile import TemporaryDirectory
import struct
import unittest
from unittest.mock import patch
import zipfile
from scripts import native_launcher as launcher, setup_modular as modular, verify_portable_start as portable
from scripts.odk_core.report import file_hash


class LauncherTests(unittest.TestCase):
    def test_native_gui_x64_with_resources(self):
        raw=launcher.launcher_bytes(); off=struct.unpack_from('<I',raw,60)[0]
        self.assertEqual(raw[:2],b'MZ'); self.assertEqual(raw[off:off+4],b'PE\0\0')
        self.assertEqual(struct.unpack_from('<H',raw,off+4)[0],0x8664)
        optional=off+24
        self.assertEqual(struct.unpack_from('<H',raw,optional)[0],0x20b)
        self.assertEqual(struct.unpack_from('<H',raw,optional+68)[0],2)
        self.assertGreater(struct.unpack_from('<I',raw,optional+112+16)[0],0)
        for name in (b'CreateProcessW',b'KERNEL32.dll',b'USER32.dll'):
            self.assertIn(name,raw)

    def test_install_idempotent(self):
        with TemporaryDirectory() as t:
            root=Path(t); self.assertEqual(launcher.install(root),'installed')
            self.assertEqual(file_hash(root/'ORBIT.exe'),launcher.SHA256)
            self.assertEqual(launcher.install(root),'present')
            self.assertEqual(list(root.iterdir()),[root/'ORBIT.exe'])

    def test_existing_classic_preserved(self):
        with TemporaryDirectory() as t:
            root=Path(t); exe=root/'ORBIT.exe';exe.write_bytes(b'old')
            self.assertEqual(launcher.install(root),'existing_preserved');self.assertEqual(exe.read_bytes(),b'old')

    def test_link_preserved(self):
        import os
        with TemporaryDirectory() as t:
            root=Path(t); source=root/'other';source.write_bytes(b'old');os.link(source,root/'ORBIT.exe')
            self.assertEqual(launcher.install(root),'existing_preserved');self.assertEqual(source.read_bytes(),b'old')


class MinimalPortable(unittest.TestCase):
    def setUp(self):
        from tests.test_bis9_consolidation import RuntimeEvidence
        from tests.test_setup_auto import deployment
        f=RuntimeEvidence();f.setUp();self.addCleanup(f.doCleanups);f.kit();deployment(f.root);self.root=f.root
        self.archive=modular.export_runtime(self.root)

    def verify(self, path=None, **kw):
        with TemporaryDirectory() as t:
            return portable.inspect_candidate(self.root,path or self.archive,Path(t),**kw)

    def test_minimal_archive_verified_without_sources(self):
        result=self.verify(include_odk=False);self.assertFalse(result['include_odk']);self.assertEqual(result['launcher_sha256'],launcher.SHA256)
        with zipfile.ZipFile(self.archive) as z:
            self.assertEqual(z.read('.orbit-launch-mode'),b'modular\r\n'); self.assertIn('ORBIT.exe',z.namelist()); self.assertNotIn('ODK.bat',z.namelist());self.assertNotIn('app.py',z.namelist())

    def test_wrong_archive_type_refused(self):
        with self.assertRaises(ValueError): self.verify(include_odk=True)
        complete=modular.export_runtime(self.root,include_odk=True)
        with self.assertRaises(ValueError): self.verify(complete,include_odk=False)

    def test_modified_launcher_refused(self):
        target=self.root/'modified.zip'
        with zipfile.ZipFile(self.archive) as src,zipfile.ZipFile(target,'w') as dst:
            for name in src.namelist(): dst.writestr(name,b'bad' if name=='ORBIT.exe' else src.read(name))
        with self.assertRaises(ValueError): self.verify(target,include_odk=False)

    def test_extra_private_file_refused(self):
        with zipfile.ZipFile(self.archive,'a') as z: z.writestr('private.db','secret')
        with self.assertRaises(ValueError): self.verify(include_odk=False)

    def test_payload_tamper_refused(self):
        target=self.root/'modified.zip'
        with zipfile.ZipFile(self.archive) as src,zipfile.ZipFile(target,'w') as dst:
            for name in src.namelist(): dst.writestr(name,b'bad' if name.endswith('/app.py') else src.read(name))
        with self.assertRaises(ValueError): self.verify(target,include_odk=False)

    def test_classic_marker_tamper_refused(self):
        target=self.root/'modified.zip'
        with zipfile.ZipFile(self.archive) as src,zipfile.ZipFile(target,'w') as dst:
            for name in src.namelist(): dst.writestr(name,b'classic\r\n' if name=='.orbit-launch-mode' else src.read(name))
        with self.assertRaises(ValueError): self.verify(target,include_odk=False)


    def test_notice_tamper_refused_for_both_formats(self):
        for include_odk in (False, True):
            with self.subTest(include_odk=include_odk):
                archive=modular.export_runtime(self.root,include_odk=include_odk)
                self.assertEqual(self.verify(archive,include_odk=include_odk)['include_odk'],include_odk)
                target=self.root/'modified-notice.zip'
                with zipfile.ZipFile(archive) as src,zipfile.ZipFile(target,'w') as dst:
                    for name in src.namelist():
                        dst.writestr(name,b'Incorrect instructions' if name=='LIRE_AVANT.txt' else src.read(name))
                with self.assertRaises(ValueError): self.verify(target,include_odk=include_odk)


class PortableProbeContracts(unittest.TestCase):
    def test_windows_reserved_aliases_and_characters(self):
        from io import BytesIO
        for name in ('COM¹.txt','LPT².log','NUL .txt','AUX.txt','a?b','a*b','a|b','a<b','a>b','a"b'):
            with self.subTest(name=name):
                stream=BytesIO()
                with zipfile.ZipFile(stream,'w') as z: z.writestr(name,b'x')
                with zipfile.ZipFile(stream) as z,self.assertRaises(ValueError): portable.archive_members(z)

    def test_probe_timeout_cannot_accept_success_marker(self):
        with TemporaryDirectory() as t:
            root=Path(t); marker=root/'probe.txt'; marker.write_text('Autotest terminé : code 0',encoding='utf-8')
            with patch.object(portable,'execute',return_value=('DELAI_DEPASSE',0,'',120)) as execute:
                with self.assertRaises(ValueError): portable.run_native_probe(root,'a'*64,marker,root,{})
            self.assertEqual(execute.call_args.args[3],120)
            self.assertEqual(execute.call_args.args[0][0],str(root/'ORBIT.exe'))

    def test_probe_needs_bounded_exact_marker(self):
        with TemporaryDirectory() as t:
            root=Path(t); marker=root/'probe.txt'
            with patch.object(portable,'execute',return_value=('OK',0,'',1)):
                with self.assertRaises(ValueError): portable.run_native_probe(root,'a'*64,marker,root,{})
                marker.write_text('x'*2048,encoding='utf-8')
                with self.assertRaises(ValueError): portable.run_native_probe(root,'a'*64,marker,root,{})
                marker.write_text('Autotest terminé : code 0',encoding='utf-8')
                portable.run_native_probe(root,'a'*64,marker,root,{})


class PostStartIntegrity(unittest.TestCase):
    def test_unchanged_stage_and_archive(self):
        with TemporaryDirectory() as t:
            root=Path(t); target=root/'stage';target.mkdir();(target/'ORBIT.exe').write_bytes(b'exe')
            archive=root/'candidate.zip';archive.write_bytes(b'zip')
            portable.verify_post_start(target,archive,portable.staged_inventory(target),file_hash(archive))

    def test_modified_removed_and_added_entries(self):
        for action in ('modify','remove','file','directory'):
            with self.subTest(action=action), TemporaryDirectory() as t:
                root=Path(t); target=root/'stage';target.mkdir();exe=target/'ORBIT.exe';exe.write_bytes(b'exe')
                archive=root/'candidate.zip';archive.write_bytes(b'zip');before=portable.staged_inventory(target)
                if action=='modify': exe.write_bytes(b'bad')
                elif action=='remove': exe.unlink()
                elif action=='file': (target/'unknown').write_bytes(b'x')
                else: (target/'unknown').mkdir()
                with self.assertRaises(ValueError): portable.verify_post_start(target,archive,before,file_hash(archive))

    def test_archive_modified_after_start(self):
        with TemporaryDirectory() as t:
            root=Path(t);target=root/'stage';target.mkdir();archive=root/'candidate.zip';archive.write_bytes(b'zip')
            before=portable.staged_inventory(target); digest=file_hash(archive);archive.write_bytes(b'new')
            with self.assertRaises(ValueError): portable.verify_post_start(target,archive,before,digest)

    def test_rejects_hardlinked_file(self):
        import os
        with TemporaryDirectory() as t:
            root=Path(t);target=root/'stage';target.mkdir();outside=root/'private';outside.write_bytes(b'x')
            os.link(outside,target/'linked')
            with self.assertRaises(ValueError): portable.staged_inventory(target)
