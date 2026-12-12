import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from orbit.core import trace_paths, volume_probe, storage
from orbit.core.db import connection
from orbit.core.privacy import Rules
from orbit.collectors import sources, details, live

GUID='\\\\?\\Volume{12345678-1234-1234-1234-123456789abc}\\'

class Kernel:
    def __init__(self):
        self.mask=8; self.kind=3; self.guid=GUID; self.calls=[]; self.mode=0
    def GetLogicalDrives(self): return self.mask
    def GetDriveTypeW(self,root): self.calls.append(('type',root)); return self.kind
    def GetVolumeNameForVolumeMountPointW(self,root,buf,n):
        self.calls.append(('guid',root)); buf.value=self.guid; return bool(self.guid)
    def GetThreadErrorMode(self): return self.mode
    def SetThreadErrorMode(self,mode,saved):
        if saved is not None: saved._obj.value=self.mode
        self.mode=mode; return 1

class VolumeTests(unittest.TestCase):
    def setUp(self):
        self.k=Kernel(); self.guard=Mock(return_value=True); self.stat=Mock(return_value=SimpleNamespace(st_mode=stat.S_IFREG,st_size=123))
    def inspect(self,path=r'D:\Films\film.mkv',rules=Rules(),name='film.mkv'):
        return volume_probe.inspect_current(path,rules,name,kernel=self.k,guard=self.guard,lstat=self.stat)
    def test_strict_path(self):
        self.assertEqual(volume_probe.probe_path('d:/Films/épisode.mkv'),r'D:\Films\épisode.mkv')
        for path in ('D:relative',r'\\server\share\x',r'\\?\D:\x',r'D:\..\x',r'D:\NUL.txt',r'D:\CON .txt',r'D:\COM¹',r'D:\x:stream',r'D:\a.\x',r'D:\SHORT~1\x',r'D:\a\\b',r'D:\a?b'):
            with self.subTest(path=path): self.assertIsNone(volume_probe.probe_path(path))
    def test_local_file_guid_and_size(self):
        result=self.inspect(); self.assertEqual(result,{'root':'D:\\','drive_type':'Fixe','guid':GUID,'target':'Fichier','size':123})
        self.assertEqual(self.k.mode,0); self.assertIn('aucune identité historique',volume_probe.describe(result)); self.assertIn('non enregistré',volume_probe.describe(result))
    def test_network_optical_and_missing_never_probe_file(self):
        for mask,kind in ((0,3),(8,4),(8,5)):
            self.k.mask=mask; self.k.kind=kind
            with self.assertRaises(ValueError): self.inspect()
        self.guard.assert_not_called(); self.stat.assert_not_called(); self.assertEqual(self.k.mode,0)
    def test_folder_and_app_exclusions_before_native_calls(self):
        for rules in (Rules.parse(r'dossier:C:\Private'),Rules.parse('app:vlc.exe')):
            with self.assertRaises(ValueError): self.inspect(rules=rules,name='vlc.exe')
        self.assertEqual(self.k.calls,[]); self.guard.assert_not_called()
    def test_guard_rejection_never_stats_leaf(self):
        self.guard.return_value=False
        with self.assertRaises(ValueError): self.inspect()
        self.stat.assert_not_called(); self.assertEqual(self.k.mode,0)
    def test_leaf_reparse_refused_even_after_guard(self):
        self.stat.return_value.st_file_attributes=0x400
        with self.assertRaises(ValueError): self.inspect()
    def test_directory_no_size(self):
        self.stat.return_value.st_mode=stat.S_IFDIR
        self.assertIsNone(self.inspect()['size'])
    def test_invalid_guid_not_exposed(self):
        self.k.guid='not a volume guid'
        with self.assertRaises(ValueError): self.inspect()
        self.guard.assert_not_called(); self.stat.assert_not_called()
    def test_drive_change_during_probe_rejected(self):
        def change(path): self.k.guid=GUID.replace('123456789abc','123456789def'); return self.stat.return_value
        with self.assertRaises(ValueError): volume_probe.inspect_current(r'D:\x',Rules(),kernel=self.k,guard=self.guard,lstat=change)
    def test_unsupported_platform(self):
        with patch.object(volume_probe.os,'name','posix'):
            with self.assertRaises(ValueError): volume_probe.inspect_current(r'D:\x',Rules())

class NameTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.db=Path(tmp.name)/'db.sqlite'; storage.migrate_db(self.db)
    def add(self,path,t,cat=sources.CAT_FILE_OPENED):
        with connection(self.db) as con:
            con.execute('INSERT INTO events(shortcut_path,target_path,event_time,source,category) VALUES(?,?,?,?,?)',(str(t),path,t,live.SOURCE,cat))
    def test_same_name_other_drives_not_same_identity(self):
        start=r'D:\Films\film.mkv'
        for p,t in [(start,50),(r'C:\Films\film.mkv',40),(r'E:\Backup\film.mkv',0),('F:/copy/film.mkv',20),(r'C:\Films\FILM.mkv',30),(r'D:\oldfilm.mkv',10),(r'\\server\share\film.mkv',60),(r'D:\..\film.mkv',70),(r'G:\web\film.mkv',80)]:
            self.add(p,t,details.CAT_WEB if t==80 else sources.CAT_FILE_OPENED)
        before=self.db.read_bytes(); rows,more=trace_paths.basename_rows(self.db,start)
        self.assertEqual([r[0] for r in rows],[r'C:\Films\film.mkv','F:/copy/film.mkv',r'E:\Backup\film.mkv']); self.assertFalse(more); self.assertEqual(before,self.db.read_bytes())
    def test_bounded_and_validated(self):
        self.add(r'C:\x',2); self.add(r'E:\x',3)
        rows,more=trace_paths.basename_rows(self.db,r'D:\x',limit=1); self.assertEqual(len(rows),1); self.assertTrue(more)
        for path in ('x','D:\\',r'\\server\x'):
            with self.assertRaises(ValueError): trace_paths.basename_rows(self.db,path)
        with self.assertRaises(ValueError): trace_paths.basename_rows(self.db,r'D:\x',limit=201)

class DispatchTests(unittest.TestCase):
    def fixture(self):
        from tests import qt_stubs
        from orbit.ui import annex_view as view
        item=(Path('synthetic.db'),42,('—','film.mkv',r'D:\Films\film.mkv',sources.CAT_FILE_OPENED,live.SOURCE,'Élevée',''),20)
        w=SimpleNamespace(valid_inspected=Mock(return_value=item),_collection_paused=False,worker_idle=Mock(return_value=True),_inspector_generation=2,current_view='history',_around=Mock(),_manual_reader=Mock())
        w.inspect_read_preview=lambda *args: view.AnnexMixin.inspect_read_preview(w,*args)
        return view,w,item
    def test_native_read_not_inline_and_stale_result_discarded(self):
        view,w,item=self.fixture()
        with patch.object(view.sources,'EXCLUSIONS',Rules()),patch.object(view.volume_probe,'inspect_current',return_value={}) as probe,patch.object(view.polling,'set_active'):
            view.AnnexMixin.inspect_current_target(w); probe.assert_not_called()
            task=w._manual_reader.submit.call_args.args[0]; result=task.read(); probe.assert_called_once()
            w._around.reset_mock(); w._inspector_generation+=1; task.done(result); w._around.setText.assert_not_called()
    def test_imported_reference_no_native_probe(self):
        view,w,item=self.fixture(); data=list(item[2]); data[4]=details.VLC; w.valid_inspected.return_value=(item[0],item[1],tuple(data),item[3])
        view.AnnexMixin.inspect_current_target(w); w._manual_reader.submit.assert_not_called()
    def test_same_name_preview_stays_in_reader(self):
        view,w,item=self.fixture()
        with patch.object(view.trace_paths,'basename_rows',return_value=([],False)) as query,patch.object(view.polling,'set_active'):
            view.AnnexMixin.inspect_same_name(w); query.assert_not_called(); task=w._manual_reader.submit.call_args.args[0]; task.done(task.read()); query.assert_called_once_with(item[0],item[2][2]); self.assertIn('aucune identité',w._around.setText.call_args.args[0])
