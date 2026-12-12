import json
from datetime import date, datetime
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from orbit.collectors import sources, live, details, system_preview
from orbit.core import intelligence as I, storage, history
from orbit.core.db import connection
from orbit.core.privacy import Rules

TODAY=date(2026,12,9)

class IntelligenceTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.db=Path(tmp.name)/'history.db'; storage.migrate_db(self.db)
        self.req=I.parse('tout 7 jours',TODAY)

    def insert(self, rows):
        with connection(self.db) as con:
            con.executemany('INSERT INTO events(shortcut_path,event_time,source,category,target_path,display_name) VALUES(?,?,?,?,?,?)',[(str(i),*r) for i,r in enumerate(rows)])

    def stamp(self, day, hour=12): return datetime(2026,12,day,hour).timestamp()

    def test_parser_periods_and_synonyms(self):
        for query,cat,first,last in [('Quels jeux en octobre 2026 ?', 'jeux',date(2026,10,1),date(2026,10,31)),('vidéos 2024','medias',date(2024,1,1),date(2024,12,31)),('fichiers hier','fichiers',date(2026,12,8),date(2026,12,8)),('tout 7 jours','tout',date(2026,12,3),TODAY),('système 2026-12-01 au 2026-12-08','systeme',date(2026,12,1),date(2026,12,8))]:
            with self.subTest(query=query): self.assertEqual(I.parse(query,TODAY),I.Request(cat,first,last))

    def test_invalid_queries_not_broadened(self):
        for query in ('fichiers','tout 0 jours','tout 367 jours','web 2026-02-30','jeux en octobre','fichiers hier et aujourd’hui','tout 2026-12-09 au 2026-12-01','tout 1970','effacer tout','tout 2100','tout 2026; DROP TABLE events'):
            with self.subTest(query=query),self.assertRaises(ValueError): I.parse(query,TODAY)

    def test_category_and_date_bounds(self):
        self.insert([(self.stamp(8),live.SOURCE,live.APP,r'C:\a.exe','a'),(self.stamp(8),details.STEAM,details.CAT_GAME,'','jeu'),(0,details.VLC,details.CAT_MEDIA,r'D:\a.mp4','a'),(self.stamp(2),details.STEAM,details.CAT_GAME,'','jeu')])
        r=I.investigate(self.db,I.parse('jeux 7 jours',TODAY))
        self.assertEqual(r['current']['records'],1); self.assertEqual(r['previous']['records'],1)
        self.assertEqual(r['current']['sources'],{'steam':1}); self.assertEqual(r['current']['classes'],{'D':1})

    def test_graph_literal_path_and_role_only(self):
        p=r'D:\file.exe'
        self.insert([(self.stamp(8),live.SOURCE,live.APP,p,'exe'),(self.stamp(7),live.SOURCE,live.APP,p,'exe'),(self.stamp(6),sources.SRC_RECENT_LNK,sources.CAT_APP,p,'exe'),(self.stamp(5),sources.SRC_RECENT_LNK,sources.CAT_APP,p,'exe'),(self.stamp(8),live.SOURCE,live.APP,p.lower(),'exe'),(self.stamp(8),live.SOURCE,live.APP,r'C:\file.exe','exe'),(self.stamp(8),details.CHROME,details.CAT_WEB,p,'exe')])
        r=I.investigate(self.db,self.req)['current']; self.assertEqual(r['records'],7)
        self.assertEqual([(n['path'],n['role'],n['count']) for n in r['nodes']],[(p,'processus',2),(p,'reference',2)])
        self.assertEqual(len({i for n in r['nodes'] for i in n['ids']}),4)

    def test_no_graph_for_unc_and_ambiguous_paths(self):
        for p in (r'\\server\share\secret',r'D:\a\..\secret',r'D:\a:stream'):
            self.insert([(self.stamp(8),live.SOURCE,live.APP,p,'a'),(self.stamp(7),live.SOURCE,live.APP,p,'a')]); self.assertFalse(I.investigate(self.db,self.req)['current']['nodes'])
            with connection(self.db) as con: con.execute('DELETE FROM events')

    def test_exclusions_precede_cap(self):
        self.insert([(self.stamp(9),live.SOURCE,live.APP,r'D:\secret\a.exe','a.exe'),(self.stamp(8),live.SOURCE,live.APP,r'C:\public.exe','public.exe')])
        r=I.investigate(self.db,self.req,rules=Rules.parse(r'dossier:D:\secret'),limit=1)['current']
        self.assertEqual(r['records'],1); self.assertFalse(r['limited']); self.assertEqual(r['days'],{'2026-12-08':1})

    def test_limit_no_false_full_result(self):
        self.insert([(self.stamp(8,i),live.SOURCE,live.APP,r'D:\a.exe','a') for i in range(1,6)])
        r=I.investigate(self.db,self.req,limit=2)
        self.assertEqual(r['current']['records'],2); self.assertTrue(r['current']['limited']); self.assertIn('limite atteinte',I.text(r)); self.assertEqual(r['current']['nodes'][0]['count'],2)

    def test_diagnostic_labels_are_allowlisted(self):
        label=system_preview.LABELS[('Microsoft-Windows-Kernel-Power',41)]
        self.insert([(self.stamp(8),details.SYSTEM,details.CAT_SYSTEM,'',label),(self.stamp(7),details.SYSTEM,details.CAT_SYSTEM,'','secret')])
        r=I.investigate(self.db,self.req); s=I.text(r)
        self.assertIn(label,s); self.assertNotIn('secret',s); self.assertIn('pas des causes confirmées',s)

    def test_cancel_deadline_and_bad_limit(self):
        with self.assertRaises(history.QueryCancelled): I.investigate(self.db,self.req,cancelled=lambda:True)
        with patch.object(I,'BUDGET',0),self.assertRaises(TimeoutError): I.investigate(self.db,self.req)
        for n in (False,0,10001):
            with self.assertRaises(ValueError): I.investigate(self.db,self.req,limit=n)

    def test_report_minimization_and_readonly(self):
        self.insert([(self.stamp(8),live.SOURCE,live.APP,r'D:\secret.exe','secret'),(self.stamp(7),live.SOURCE,live.APP,r'D:\secret.exe','secret')]); before=self.db.read_bytes()
        dest=self.db.with_name('report.json'); self.assertEqual(I.export_report(self.db,dest,self.req),2)
        data=json.loads(dest.read_text()); self.assertNotIn('secret',dest.read_text()); self.assertNotIn('nodes',data['current']); self.assertFalse(data['continuous_coverage_known']); self.assertEqual(before,self.db.read_bytes())

    def test_failed_export_keeps_old_report(self):
        dest=self.db.with_name('report.json'); dest.write_text('old')
        with patch.object(I,'BUDGET',0),self.assertRaises(TimeoutError): I.export_report(self.db,dest,self.req)
        self.assertEqual(dest.read_text(),'old')

    def test_equal_period_and_empty_coverage(self):
        r=I.investigate(self.db,self.req); self.assertEqual(r['prior'].last,date(2026,12,2)); self.assertEqual((r['prior'].last-r['prior'].first).days,6)
        self.assertIn('absence de ligne ≠ inactivité',I.text(r)); self.assertEqual(r['current']['records'],0)

    def test_prior_not_available_at_lower_bound(self):
        r=I.investigate(self.db,I.parse('tout 1971-01-01',TODAY)); self.assertIsNone(r['prior']); self.assertIsNone(r['previous'])

    def test_query_snapshot_under_wal(self):
        self.insert([(self.stamp(8),live.SOURCE,live.APP,r'C:\a.exe','a')])
        with connection(self.db) as con: con.execute('PRAGMA journal_mode=WAL')
        original=I._read; calls=[]
        def read(*args):
            result=original(*args); calls.append(1)
            if len(calls)==1:
                with connection(self.db) as con: con.execute('INSERT INTO events(shortcut_path,event_time,source,category) VALUES(?,?,?,?)',('new',self.stamp(2),live.SOURCE,live.APP))
            return result
        with patch.object(I,'_read',side_effect=read): r=I.investigate(self.db,self.req)
        self.assertEqual(r['previous']['records'],0); self.assertEqual(I.investigate(self.db,self.req)['previous']['records'],1)

    def test_temporal_groups_and_nearby_signals(self):
        t=self.stamp(8)
        self.insert([(t,live.SOURCE,live.APP,r'C:\a.exe','a'),(t-60,details.SYSTEM,details.CAT_SYSTEM,'','Signal de transition vers la veille'),(t-960,live.SOURCE,live.APP,r'C:\b.exe','b'),(t-1861,live.SOURCE,live.APP,r'C:\c.exe','c')])
        result=I.investigate(self.db,self.req); cur=result['current']
        self.assertEqual(cur['group_count'],2); self.assertEqual([g['count'] for g in cur['groups']],[3,1])
        self.assertEqual([n[0] for n in cur['signal_context'][0][1]],[1,3]); self.assertIn('aucun lien causal établi',I.text(result))
        self.assertNotIn('groups',I.aggregate(result)['current'])

    def test_same_timestamp_is_not_before_after_proof(self):
        t=self.stamp(8)
        self.insert([(t,live.SOURCE,live.APP,r'C:\a.exe','a'),(t,details.SYSTEM,details.CAT_SYSTEM,'','Signal de transition vers la veille')])
        result=I.investigate(self.db,self.req); self.assertEqual(result['current']['group_count'],1)
        self.assertEqual(result['current']['groups'][0]['ids'],[2,1]); self.assertIn('Ni sessions réelles',I.text(result))

    def test_groups_display_bound(self):
        t=self.stamp(8)
        self.insert([(t-i*1000,live.SOURCE,live.APP,r'C:\a.exe','a') for i in range(50)])
        cur=I.investigate(self.db,self.req)['current']; self.assertEqual(cur['group_count'],50); self.assertEqual(len(cur['groups']),30)

    def test_curly_apostrophe(self):
        self.assertEqual(I.parse('fichiers aujourd’hui',TODAY).first,TODAY)


# Verify the real MainWindow command dispatch, using the existing Qt test doubles.
from tests import qt_stubs
from orbit.ui import main
from unittest.mock import Mock

class IntelligenceUITests(unittest.TestCase):
    def test_preview_uses_existing_read_lane(self):
        window=Mock(); window._collection_paused=False; window.worker_idle.return_value=True
        with patch.object(main.QInputDialog,'getText',return_value=('tout 7 jours',True)):
            main.MainWindow.intelligence_workspace.__wrapped__(window)
        window._explorer_preview.assert_called_once()
        self.assertIs(window._explorer_preview.call_args.args[2],I.text)
        window.submit_maintenance.assert_not_called()

    def test_cancel_does_not_read_or_export(self):
        window=Mock(); window._collection_paused=False; window.worker_idle.return_value=True
        with patch.object(main.QInputDialog,'getText',return_value=('tout 7 jours',False)):
            main.MainWindow.intelligence_workspace.__wrapped__(window,True)
        window._explorer_preview.assert_not_called(); window.submit_maintenance.assert_not_called()

    def test_export_requires_consent(self):
        window=Mock(); window._collection_paused=False; window.worker_idle.return_value=True
        with patch.object(main.QInputDialog,'getText',return_value=('tout 7 jours',True)),patch.object(main.QMessageBox,'Yes',1),patch.object(main.QMessageBox,'No',2),patch.object(main.QMessageBox,'question',return_value=2):
            main.MainWindow.intelligence_workspace.__wrapped__(window,True)
        window.submit_maintenance.assert_not_called()

if __name__=='__main__': unittest.main()
