"""Full stored paths and reference-only investigation, no new collection."""
import hashlib
from pathlib import Path, PureWindowsPath
import tempfile
import unittest
from unittest.mock import patch
from orbit.collectors import details, live, sources
from orbit.core import storage, trace_paths
from orbit.core.db import connection
from orbit.ui import annex
from scripts.odk_core import report


class PathTests(unittest.TestCase):
    def test_complete_path_not_parent(self):
        path=r'C:\Program Files\VideoLAN\VLC\vlc.exe'
        self.assertEqual(trace_paths.display_target(path),path)
        self.assertEqual(trace_paths.display_target(''),'—')
        self.assertIn('Fichier utilisé non identifié',trace_paths.path_role(path,live.SOURCE,live.APP))
    def test_folder_and_media_distinct(self):
        self.assertIn('aucun fichier enfant',trace_paths.path_role(r'D:\Films',live.SOURCE,live.FOLDER))
        self.assertIn('lecture et date non confirmées',trace_paths.path_role(r'D:\Films\film.mkv',details.VLC,details.CAT_MEDIA))
    def test_inspector_keeps_separate_drive_and_role(self):
        fields=dict(annex.inspector_fields(['—','film.mkv',r'D:\Films\film.mkv',details.CAT_MEDIA,details.VLC,'Faible','']))
        self.assertEqual(fields['Lecteur enregistré'],'D:')
        self.assertEqual(fields['Chemin'],r'D:\Films\film.mkv')
        self.assertIn('référencé',fields['Nature du chemin'])
    def test_drive_is_not_volume_identity(self):
        for path,drive in [(r'd:\films\x','D:'),(r'\\?\E:\films\x','E:'),('F:/x','F:'),(r'\\server\share\x',''),('D:relative',''),('https://x',''),('', ''),(None,'')]:
            with self.subTest(path=path): self.assertEqual(trace_paths.recorded_drive(path),drive)
    def test_vlc_process_only(self):
        self.assertTrue(trace_paths.is_vlc_process(r'C:\VLC\VLC.EXE',live.SOURCE,live.APP))
        self.assertFalse(trace_paths.is_vlc_process(r'C:\VLC\VLC.EXE',sources.SRC_RECENT_LNK,sources.CAT_APP))
        self.assertFalse(trace_paths.is_vlc_process(r'D:\VLC.EXE',live.SOURCE,live.FOLDER))
        self.assertFalse(trace_paths.can_investigate('https://example.test',details.CAT_WEB))


class RecordedRowsTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.db=Path(tmp.name)/'activity.db'; storage.migrate_db(self.db)
    def add(self,path,stamp,source=live.SOURCE,cat=live.APP):
        with connection(self.db) as con:
            con.execute('INSERT INTO events(shortcut_path,target_path,display_name,event_time,source,category) VALUES(?,?,?,?,?,?)',(str(con.execute('SELECT count(*) FROM events').fetchone()[0]),path,'fixture',stamp,source,cat))
    def test_exact_path_keeps_disks_case_and_undated_distinct(self):
        path=r'D:\Films\x.mkv'
        for p,t in [(path,20),(path,0),(r'C:\Films\x.mkv',30),(r'D:\Films\X.mkv',40),(path+'.bak',50)]: self.add(p,t)
        before=self.db.read_bytes(); rows,more=trace_paths.recorded_rows(self.db,path=path)
        self.assertEqual([(r[0],r[1]) for r in rows],[(path,20),(path,0)])
        self.assertFalse(more); self.assertEqual(before,self.db.read_bytes())
    def test_vlc_references_only_no_temporal_association(self):
        self.add(r'C:\VLC\vlc.exe',20)
        self.add(r'D:\Films\film.mkv',0,details.VLC,details.CAT_MEDIA)
        self.add(r'E:\Films\film.mkv',0,details.VLC,details.CAT_MEDIA)
        self.add(r'F:\Films\other.mkv',30,sources.SRC_RECENT_LNK,sources.CAT_FILE_OPENED)
        rows,more=trace_paths.recorded_rows(self.db,vlc=True,limit=1)
        self.assertTrue(more); self.assertEqual(rows[0][1:3],(0,details.VLC))
        rows,more=trace_paths.recorded_rows(self.db,vlc=True)
        self.assertEqual({r[0] for r in rows},{r'D:\Films\film.mkv',r'E:\Films\film.mkv'})
    def test_reject_bad_queries(self):
        for kw in ({},{'path':'relative'},{'path':r'C:\a','vlc':True},{'vlc':True,'limit':0},{'vlc':True,'limit':201}):
            with self.subTest(kw=kw),self.assertRaises(ValueError):trace_paths.recorded_rows(self.db,**kw)
    def test_selection_export_refuses_redirected_destination(self):
        with patch.object(sources,'local_non_redirected_path',return_value=False):
            with self.assertRaises(ValueError):annex.export_selection(self.db,self.db.parent/'output.csv',[1])
    def test_selection_export_refuses_database_sidecar_alias(self):
        import os
        sidecar=Path(str(self.db)+'-journal'); sidecar.write_bytes(b'protected'); dest=self.db.parent/'alias.csv'
        try: os.link(sidecar,dest)
        except OSError:
            dest.write_bytes(b'protected')
            with patch('os.path.samefile',side_effect=lambda a,b: Path(b)==sidecar):
                with self.assertRaises(ValueError):annex.export_selection(self.db,dest,[1])
            return
        with self.assertRaises(ValueError):annex.export_selection(self.db,dest,[1])
        self.assertEqual(sidecar.read_bytes(),b'protected')


class PortableHashTests(unittest.TestCase):
    def test_windows_path_order_matches_posix_text_order(self):
        root=PureWindowsPath('C:/root'); paths=[root/'orbit/a.py',root/'orbit/Z.py',root/'orbit/B.py']
        self.assertEqual([p.name for p in report._portable_order(root,paths)],['B.py','Z.py','a.py'])
    def test_source_hash_preserves_group_order_and_exact_case(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); (root/'orbit/assets').mkdir(parents=True)
            names=['app.py','requirements.txt','orbit/Z.py','orbit/a.py','orbit/assets/B.bin','orbit/assets/z.bin']
            h=hashlib.sha256()
            for i,name in enumerate(names):
                content=str(i).encode(); (root/name).write_bytes(content)
                h.update(name.encode()+b'\0'+content+b'\0')
            self.assertEqual(report.source_hash(root),h.hexdigest())


class InspectorDispatchTests(unittest.TestCase):
    def fixture(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from tests import qt_stubs
        from orbit.ui import annex_view
        item=(Path('synthetic.db'),42,('—','vlc.exe',r'C:\VLC\vlc.exe',live.APP,live.SOURCE,'Élevée',''),20)
        w=SimpleNamespace(valid_inspected=Mock(return_value=item),_collection_paused=False,worker_idle=Mock(return_value=True),_inspector_generation=2,current_view='history',_around=Mock(),_manual_reader=Mock())
        return annex_view,w,item
    def test_path_read_scheduled_not_inline_and_stale_result_ignored(self):
        view,w,item=self.fixture()
        with patch.object(view.trace_paths,'path_history_summary',return_value={'rows':[],'limited':False,'total':0,'dated':0,'unknown':0,'sources':()}) as query,patch.object(view.polling,'set_active'):
            view.AnnexMixin.inspect_recorded_paths(w,False)
            query.assert_not_called(); task=w._manual_reader.submit.call_args.args[0]
            result=task.read(); query.assert_called_once_with(item[0],item[2][2])
            w._around.reset_mock(); w._inspector_generation+=1; task.done(result); w._around.setText.assert_not_called()
    def test_vlc_explicit_read_has_no_temporal_claim(self):
        view,w,item=self.fixture()
        result=([(r'D:\Films\film.mkv',0,details.VLC,'film.mkv',details.CAT_MEDIA,'Faible','')],False)
        with patch.object(view.trace_paths,'recorded_rows',return_value=result) as query,patch.object(view.polling,'set_active'):
            view.AnnexMixin.inspect_recorded_paths(w,True)
            task=w._manual_reader.submit.call_args.args[0]; task.done(task.read())
            query.assert_called_once_with(item[0],vlc=True)
            text=w._around.setText.call_args.args[0]
            self.assertIn('aucun lien établi',text); self.assertIn('Date inconnue',text); self.assertIn(r'D:\Films\film.mkv',text)
    def test_paused_read_not_submitted(self):
        view,w,item=self.fixture(); w._collection_paused=True
        view.AnnexMixin.inspect_recorded_paths(w,False); w._manual_reader.submit.assert_not_called()
