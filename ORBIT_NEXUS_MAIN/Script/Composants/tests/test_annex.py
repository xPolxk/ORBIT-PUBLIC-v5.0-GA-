"""Annex UI logic; real widgets are still qualified separately under Windows."""
import csv
from datetime import datetime,date,timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch
from types import SimpleNamespace
from orbit.ui import annex
from orbit.core import storage, analytics
from orbit.core.db import connection
from orbit.collectors import sources


class AnnexLogicTests(unittest.TestCase):
    def test_accent_and_case_insensitive_palette(self):
        self.assertEqual(annex.ranked_commands('REGLAGES',['Actualiser','Réglages']),['Réglages'])
    def test_subsequence_and_multi_token(self):
        self.assertEqual(annex.ranked_commands('rcst jour',['Actualiser','Reconstruire une journée']),['Reconstruire une journée'])
    def test_order_and_empty_palette(self):
        labels=['Exporter','Actualiser']; self.assertEqual(annex.ranked_commands('',labels),labels)
        self.assertEqual(annex.ranked_commands('zzzz',labels),[])
    def test_filters_keep_scope(self):
        self.assertEqual(annex.filter_chips('Archives','Tout','Chrome','Tout'),[('scope','Archives'),('source','Chrome')])
    def test_inspector_keeps_unknown_date_and_provenance(self):
        fields=dict(annex.inspector_fields(['Date inconnue','document','','Référence',sources.SRC_RECENTDOCS,'Faible','']))
        self.assertEqual(fields['Date indicative'],'Date inconnue'); self.assertEqual(fields['Chemin'],'Non fourni'); self.assertIn('indirecte',fields['Provenance'])
        self.assertIsNone(annex.inspector_fields(['bad']))


class AnnexDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup); self.db=Path(self.tmp.name)/'activity.db'; storage.migrate_db(self.db)
        self.stamp=datetime(2026,12,7,12).timestamp()
    def add(self,stamp,path=r'C:\\Projet\\a.txt',name='a',source='fixture',category=sources.CAT_FILE_OPENED):
        with connection(self.db) as con:
            return con.execute('INSERT INTO events(shortcut_path,target_path,display_name,event_time,source,category) VALUES(?,?,?,?,?,?)',(f'row-{con.execute("SELECT count(*) FROM events").fetchone()[0]}',path,name,stamp,source,category)).lastrowid
    def test_context_exact_bounds_all_sources(self):
        for i,offset in enumerate((-901,-900,0,900,901)):
            self.add(self.stamp+offset,source=str(i))
        self.add(0)
        rows,truncated=annex.context_rows(self.db,self.stamp)
        self.assertEqual([r[2] for r in rows],['1','2','3']); self.assertFalse(truncated)
    def test_context_limit_and_no_changes(self):
        for i in range(3): self.add(self.stamp+i)
        before=self.db.read_bytes(); rows,truncated=annex.context_rows(self.db,self.stamp,limit=2)
        self.assertEqual(len(rows),2); self.assertTrue(truncated); self.assertEqual(before,self.db.read_bytes())
    def test_context_dense_window_keeps_pivot_and_closest(self):
        for i in range(30): self.add(self.stamp-800+i)
        a=self.add(self.stamp-1); pivot=self.add(self.stamp); b=self.add(self.stamp+1)
        rows,truncated=annex.context_rows(self.db,self.stamp,limit=3,pivot_id=pivot)
        self.assertEqual([r[-1] for r in rows],[a,pivot,b]); self.assertTrue(truncated)
    def test_context_same_timestamp_keeps_selected_id(self):
        ids=[self.add(self.stamp) for _ in range(10)]
        rows,truncated=annex.context_rows(self.db,self.stamp,limit=2,pivot_id=ids[-1])
        self.assertEqual([r[-1] for r in rows],[ids[-2],ids[-1]]); self.assertTrue(truncated)
        rows,truncated=annex.context_rows(self.db,self.stamp,limit=1,pivot_id=ids[-1])
        self.assertEqual([r[-1] for r in rows],[ids[-1]]); self.assertTrue(truncated)
    def test_context_stale_pivot_refused(self):
        pivot=self.add(self.stamp)
        for invalid in (0,True,999):
            with self.assertRaises(ValueError): annex.context_rows(self.db,self.stamp,pivot_id=invalid)
        with self.assertRaises(ValueError): annex.context_rows(self.db,self.stamp+1,pivot_id=pivot)
    def test_context_range_options_and_exact_limits(self):
        for offset in (-1800,-301,-300,0,300,301,1800,1801): self.add(self.stamp+offset)
        for minutes,expected in ((5,[-300,0,300]),(15,[-301,-300,0,300,301]),(30,[-1800,-301,-300,0,300,301,1800])):
            rows,truncated=annex.context_rows(self.db,self.stamp,minutes=minutes)
            self.assertEqual([r[1]-self.stamp for r in rows],expected); self.assertFalse(truncated)
        for minutes in (True,0,7,5.0):
            with self.assertRaises(ValueError): annex.context_rows(self.db,self.stamp,minutes=minutes)
    def test_invalid_context(self):
        for stamp in (0,-1,None,float('nan'),float('inf'),True):
            with self.subTest(stamp=stamp),self.assertRaises(ValueError): annex.context_rows(self.db,stamp)
    def test_selection_export_default_redacts(self):
        a=self.add(self.stamp,name='secret'); self.add(self.stamp+1,name='not selected')
        dest=Path(self.tmp.name)/'select.csv'; self.assertEqual(annex.export_selection(self.db,dest,[a,a]),1)
        with dest.open(encoding='utf-8-sig',newline='') as f: rows=list(csv.reader(f,delimiter=';'))
        self.assertEqual(len(rows),2); self.assertEqual(rows[1][1:3],['','']); self.assertNotIn('secret',dest.read_text(encoding='utf-8-sig'))
    def test_selection_missing_leaves_existing_file(self):
        dest=Path(self.tmp.name)/'select.csv'; dest.write_text('keep')
        with self.assertRaises(ValueError): annex.export_selection(self.db,dest,[999])
        self.assertEqual(dest.read_text(),'keep')
    def test_selection_formula_safety(self):
        rid=self.add(self.stamp,name='=1+1'); dest=Path(self.tmp.name)/'select.csv'; annex.export_selection(self.db,dest,[rid],anonymize=False)
        self.assertIn("'=1+1",dest.read_text(encoding='utf-8-sig'))
    def test_project_boundary_and_no_date(self):
        self.add(self.stamp,r'C:\Projet\a.txt'); self.add(0,r'c:\projet\b.txt'); self.add(self.stamp,r'C:\ProjetBis\c.txt'); self.add(self.stamp,r'D:\Projet\x.txt'); self.add(self.stamp,r'\\server\share\Projet\x.txt')
        self.assertEqual(annex.project_activity(self.db,r'C:\Projet'),(2,1))
        with self.assertRaises(ValueError): annex.project_activity(self.db,'relative')
    def test_weekly_report_counts_and_observation(self):
        self.add(self.stamp); self.add(self.stamp-7*86400); self.add(0)
        analytics.record_interval(self.db,'current','app-new',self.stamp,self.stamp+2)
        analytics.record_interval(self.db,'previous','app-old',self.stamp-7*86400,self.stamp-7*86400+2)
        report=annex.weekly_summary(self.db,date(2026,12,7))
        self.assertEqual(report['counts'],[1,1]); self.assertEqual(report['new_apps'],['app-new']); self.assertEqual(report['current_days'],1); self.assertEqual(report['current_seconds'],2)
    def test_weekly_empty_is_not_measured(self):
        report=annex.weekly_summary(self.db,date(2026,12,7)); self.assertEqual(report['current_days'],0); self.assertEqual(report['previous_days'],0); self.assertEqual(report['new_apps'],[])


class AnnexUiGuards(unittest.TestCase):
    def test_delete_not_called_when_text_focused(self):
        from tests import qt_stubs
        from orbit.ui import annex_view
        w=SimpleNamespace(tree=Mock(),current_view='history',archive_selected=Mock(),selected_event_ids=Mock(return_value=[1]))
        w.tree.isAncestorOf.return_value=False
        with patch.object(annex_view.QApplication,'focusWidget',return_value=object()): annex_view.AnnexMixin.annex_shortcut(w,'archive')
        w.archive_selected.assert_not_called()
    def test_delete_from_tree_uses_existing_action(self):
        from tests import qt_stubs
        from orbit.ui import annex_view
        w=SimpleNamespace(tree=Mock(),current_view='history',archive_selected=Mock(),selected_event_ids=Mock(return_value=[1]))
        with patch.object(annex_view.QApplication,'focusWidget',return_value=w.tree): annex_view.AnnexMixin.annex_shortcut(w,'archive')
        w.archive_selected.assert_called_once_with()
    def test_context_action_preserves_range_and_marks_pivot(self):
        from tests import qt_stubs
        from orbit.ui import annex_view
        item=(Path('fixture.db'),42,(),1234)
        w=SimpleNamespace(valid_inspected=Mock(return_value=item),_context_minutes=Mock(),inspect_read_preview=Mock())
        w._context_minutes.currentText.return_value='±30 min'
        with patch.object(annex,'context_rows',return_value=([],False)) as reader:
            annex_view.AnnexMixin.inspect_around(w)
            selected,read,render=w.inspect_read_preview.call_args.args
            self.assertEqual(selected,item); read()
            reader.assert_called_once_with(item[0],1234,pivot_id=42,minutes=30)
        text=render(([('p',1234,'fixture','name','cat','rel','',42)],True))
        self.assertIn('±30 min',text); self.assertIn('Trace sélectionnée',text); self.assertIn('200 traces les plus proches',text)
    def test_old_inspection_db_refused(self):
        from tests import qt_stubs
        from orbit.ui.annex_view import AnnexMixin
        w=SimpleNamespace(_inspected=(Path('other.db'),1,(),1),_displayed_filters=object())
        self.assertIsNone(AnnexMixin.valid_inspected(w))


class AnnexTimedTests(unittest.TestCase):
    setUp=AnnexDatabaseTests.setUp
    add=AnnexDatabaseTests.add
    def test_graph_range_clips_and_reverses(self):
        self.assertEqual(annex.graph_range(245,145,359,1000,1200),(1000,1100))
        self.assertIsNone(annex.graph_range(150,152,359,1000,1200))
        self.assertIsNone(annex.graph_range(140,200,359,1000,1200))
    def test_timed_range_filters_and_paging(self):
        for i in range(5): self.add(self.stamp+i,source='a' if i!=2 else 'b')
        f=annex.TimedFilters(source='a',start_time=self.stamp+1,end_time=self.stamp+4)
        rows,count,page,total,today=annex.query_page(self.db,f,1,1,date(2026,12,7),include_ids=True)
        self.assertEqual((count,page,total,today),(2,1,5,5)); self.assertEqual(rows[0][1],self.stamp+1)
    def test_timed_range_cancelled(self):
        from orbit.core.history import QueryCancelled
        f=annex.TimedFilters(start_time=self.stamp,end_time=self.stamp+1)
        with self.assertRaises(QueryCancelled): annex.query_page(self.db,f,cancelled=lambda:True)
    def test_ordinary_filters_delegate(self):
        from orbit.core import history
        self.add(self.stamp)
        self.assertEqual(annex.query_page(self.db,history.Filters(),today=date(2026,12,7)),history.query_page(self.db,history.Filters(),today=date(2026,12,7)))
    def test_local_path_guard(self):
        self.assertTrue(annex.local_drive_path(r'C:\foo\x.txt'))
        for p in (r'\foo',r'C:foo',r'\\server\share',r'\\?\C:\foo','https://foo','',None): self.assertFalse(annex.local_drive_path(p))
