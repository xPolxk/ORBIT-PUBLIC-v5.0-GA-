"""Synthetic registry/COM adapters. No access to the user's sources."""
import codecs
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace
from orbit.collectors import historical_sources as h
from orbit.collectors import historical_preview as parser
from orbit.core.privacy import Rules
from tests.test_historical_preview import dest_fixture, user_fixture, GUID, DATE

OTHER=next(g for g in parser.USERASSIST_GUIDS if g!=GUID)

class Key(str):
    def __enter__(self): return self
    def __exit__(self,*args): return False

class Registry:
    HKEY_CURRENT_USER='HKCU'; KEY_READ=0x20019; REG_DWORD=4; REG_BINARY=3
    def __init__(self):
        self.data={g:[] for g in parser.USERASSIST_GUIDS}; self.version=5; self.settings=None; self.opens=[]; self.enum=[]; self.changing=False; self.info_calls=0
    def OpenKey(self,parent,path,reserved,access):
        assert access==self.KEY_READ and reserved==0
        self.opens.append((str(parent),path,access))
        if path==h.ROOT+r'\Settings':
            if self.settings is None: raise FileNotFoundError
            return Key('Settings')
        if str(parent)=='HKCU' and path.startswith(h.ROOT+'\\'):
            return Key(path.rsplit('\\',1)[1])
        if str(parent) in self.data and path=='Count': return Key(str(parent))
        raise AssertionError('Unexpected registry key')
    def QueryValueEx(self,key,name):
        if str(key)=='Settings': return self.settings
        assert name=='Version'; return self.version,self.REG_DWORD
    def QueryInfoKey(self,key):
        self.info_calls+=1
        return 0,len(self.data[str(key)]),self.info_calls if self.changing else 1
    def EnumValue(self,key,i):
        self.enum.append((key,i)); return self.data[str(key)][i]
    def add(self,path,raw=None,typ=3,guid=GUID):
        self.data[guid].append((codecs.encode(path,'rot_13'),user_fixture() if raw is None else raw,typ))

class RegistryTests(unittest.TestCase):
    def setUp(self): self.reg=Registry()
    def read(self,rules=Rules()): return h.userassist(rules,registry=self.reg)
    def test_explicit_hkcu_read_and_unknown_dates(self):
        self.reg.add(r'D:\Media\App.exe'); self.reg.add(r'C:\Apps\Shortcut.lnk',user_fixture(0),guid=OTHER)
        result=self.read(); self.assertEqual(result.examined,2); self.assertEqual(result.rows[0].metadata_time,DATE)
        self.assertIsNone(result.rows[1].metadata_time); self.assertEqual(result.rows[0].reference,r'D:\Media\App.exe')
        self.assertIn('Date inconnue',h.preview_text(result)); self.assertIn('pas preuves',h.preview_text(result)); self.assertFalse(result.limited)
    def test_known_folder_not_resolved(self):
        path='{12345678-1234-1234-1234-123456789abc}\\Apps\\VLC.exe'; self.reg.add(path)
        self.assertEqual(self.read().rows[0].reference,path)
    def test_reject_control_nonlocal_nonapp_and_invalid_formats(self):
        for path in ('UEME_CTLSESSION',r'\\server\share\app.exe',r'D:\a\text.txt',r'D:\..\x.exe','D:\\b\u202e.exe'):
            self.reg.add(path)
        self.reg.add(r'D:\bad.exe',b'bad'); self.reg.add(r'D:\type.exe',typ=1)
        result=self.read(); self.assertEqual(result.ignored,7); self.assertEqual(result.rows,())
    def test_refuse_all_exclusions_before_open(self):
        for rules in (Rules.parse('app:vlc.exe'),Rules.parse('dossier:D:\\Private')):
            with self.assertRaises(ValueError): self.read(rules)
        self.assertEqual(self.reg.opens,[])
    def test_non_rot13_refused(self):
        self.reg.settings=(1,self.reg.REG_DWORD)
        with self.assertRaises(ValueError): self.read()
        self.assertEqual(len(self.reg.opens),1)
    def test_unknown_version_never_enumerated(self):
        self.reg.version=3; result=self.read(); self.assertEqual(result.unavailable,2); self.assertTrue(result.limited); self.assertEqual(self.reg.enum,[])
    def test_mutation_rejected(self):
        self.reg.add(r'D:\app.exe'); self.reg.changing=True
        with self.assertRaises(ValueError): self.read()
    def test_disappearing_key_during_enumeration_is_rejected(self):
        self.reg.add(r'D:\app.exe')
        with patch.object(self.reg,'EnumValue',side_effect=FileNotFoundError), self.assertRaises(ValueError): self.read()
    def test_caps_examined_and_display(self):
        for i in range(1100): self.reg.add(fr'D:\Apps\a{i}.exe')
        result=self.read(); self.assertEqual(result.examined,1000); self.assertEqual(len(result.rows),200); self.assertTrue(result.limited)
    def test_deadline_checked_before_open(self):
        with patch.object(h.time,'monotonic',side_effect=[0,4]): result=self.read()
        self.assertTrue(result.limited); self.assertEqual(result.examined,0)

class JumpTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'1234567890abcdef.automaticDestinations-ms'; self.path.write_bytes(b'fake-container')
        self.read=Mock(return_value=dest_fixture())
    def preview(self,path=None,rules=Rules()): return h.jump_list(self.path if path is None else path,rules,reader=self.read)
    def test_local_copy_and_metadata_not_opening(self):
        original=self.path.read_bytes(); result=self.preview(); self.assertEqual(result.rows[0].metadata_time,DATE)
        self.assertEqual(result.rows[0].reference,r'C:\Synthetic\Example.txt'); self.assertEqual(self.path.read_bytes(),original)
        self.read.assert_called_once_with(self.path)
    def test_exclusion_refuses_before_read(self):
        with self.assertRaises(ValueError): self.preview(rules=Rules.parse('app:vlc.exe'))
        self.read.assert_not_called()
    def test_bad_name_and_size_refused(self):
        bad=self.path.with_name('invalid.automaticDestinations-ms'); bad.write_bytes(b'x')
        with self.assertRaises(ValueError): self.preview(bad)
        with self.path.open('wb') as f: f.truncate(h.MAX_CONTAINER+1)
        with self.assertRaises(ValueError): self.preview()
        self.read.assert_not_called()
    def test_changed_source_rejected(self):
        def changed(path): path.write_bytes(b'changed-size'); return dest_fixture()
        self.read.side_effect=changed
        with self.assertRaises(ValueError): self.preview()
    def test_bad_stream_rejected(self):
        self.read.return_value=dest_fixture()[:-1]
        with self.assertRaises(ValueError): self.preview()
    def test_native_com_read_only_and_cleanup(self):
        fake=Mock(); storage=fake.StgOpenStorage.return_value; stream=storage.OpenStream.return_value
        stream.Read.return_value=dest_fixture()
        with patch.dict('sys.modules',{'pythoncom':fake}): self.assertEqual(h._read_destlist(self.path),dest_fixture())
        fake.StgOpenStorage.assert_called_once_with(str(self.path),None,0x20,None,0)
        storage.OpenStream.assert_called_once_with('DestList',None,0x10,0); stream.Read.assert_called_once_with(parser.MAX_DESTLIST+1)
        fake.CoInitialize.assert_called_once(); fake.CoUninitialize.assert_called_once()
    def test_oversize_stream_refused_and_com_released(self):
        fake=Mock(); fake.StgOpenStorage.return_value.OpenStream.return_value.Read.return_value=b'x'*(parser.MAX_DESTLIST+1)
        with patch.dict('sys.modules',{'pythoncom':fake}), self.assertRaises(ValueError): h._read_destlist(self.path)
        fake.CoUninitialize.assert_called_once()
    def test_native_failure_cleanup(self):
        fake=Mock(); fake.StgOpenStorage.side_effect=OSError
        with patch.dict('sys.modules',{'pythoncom':fake}), self.assertRaises(OSError): h._read_destlist(self.path)
        fake.CoUninitialize.assert_called_once()

class DispatchTests(unittest.TestCase):
    def test_userassist_consent_and_no_inline_read(self):
        from tests import qt_stubs
        from orbit.ui import main, inspection_controller
        w=SimpleNamespace(_collection_paused=False,worker_idle=Mock(return_value=True),_explorer_preview=Mock())
        with patch.object(main.sources,'EXCLUSIONS',Rules()),patch.object(inspection_controller,'QMessageBox',SimpleNamespace(Yes=1,No=2,question=Mock(return_value=1))),patch.object(h,'userassist',return_value='preview') as read:
            main.MainWindow.explorer_userassist.__wrapped__(w)
            read.assert_not_called(); operation=w._explorer_preview.call_args.args[1]; self.assertEqual(operation(),'preview')
    def test_declined_consent_never_reads(self):
        from tests import qt_stubs
        from orbit.ui import main, inspection_controller
        w=SimpleNamespace(_collection_paused=False,worker_idle=Mock(return_value=True),_explorer_preview=Mock())
        with patch.object(main.sources,'EXCLUSIONS',Rules()),patch.object(inspection_controller,'QMessageBox',SimpleNamespace(Yes=1,No=2,question=Mock(return_value=2))):
            main.MainWindow.explorer_userassist.__wrapped__(w); w._explorer_preview.assert_not_called()
