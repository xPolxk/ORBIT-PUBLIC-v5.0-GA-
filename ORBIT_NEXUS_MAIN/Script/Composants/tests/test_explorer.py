import json
import os
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch
from orbit.core import explorer, history, storage
from orbit.core.db import connection
from orbit.collectors import sources, live, details


class ExplorerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name); self.db=self.root/'activity.db'; self.out=self.root/'report.json'
        self.today=date(2026,12,7); self.stamp=datetime(2026,12,7,9).timestamp()
        for name,value in {'DATA_DIR':self.root,'DB_PATH':self.db,'CONFIG_PATH':self.root/'settings.json'}.items():
            p=patch.object(storage,name,value); p.start(); self.addCleanup(p.stop)
        storage.ensure_db()
        self.insert('private-A',live.SOURCE,live.APP,self.stamp)
        self.insert('private-B',live.SOURCE,live.APP_GONE,self.stamp+10)
        self.insert('private-C',details.CHROME,details.CAT_WEB,self.stamp+20)
        self.insert('private-D',sources.SRC_JUMPLIST+' PRIVATE_SUFFIX',sources.CAT_REFERENCE,0)
        self.insert('private-E','PRIVATE_CUSTOM_SOURCE','PRIVATE_CATEGORY',self.stamp+30)
        self.insert('private-F',details.STEAM,details.CAT_GAME,self.stamp-86400)

    def insert(self,key,source,category,stamp):
        with connection(self.db,existing=True) as con:
            con.execute('INSERT INTO events(shortcut_path,target_path,display_name,event_time,source,reliability,category,note) VALUES(?,?,?,?,?,?,?,?)',
                        (key,'C:\\PRIVATE_PATH\\'+key,'PRIVATE_NAME '+key,stamp,source,sources.REL_HIGH,category,'PRIVATE_NOTE'))

    def test_evidence_depends_on_source_not_legacy_reliability(self):
        for src,cat,kind,cls in [(live.SOURCE,live.APP,'observation','O'),(live.SOURCE,live.APP_GONE,'observation_absence','O'),(details.CHROME,details.CAT_WEB,'visite_declaree','D'),(details.STEAM,details.CAT_GAME,'derniere_activite_declaree','D'),(sources.SRC_RECENT_LNK,sources.CAT_FILE_OPENED,'metadonnee_raccourci','I'),('unqualified',live.APP,'non_qualifie','N')]:
            with self.subTest(src=src,cat=cat):
                e=explorer.explain(src,cat,self.stamp)
                self.assertEqual((e.timestamp_kind,e.evidence_class),(kind,cls))
                self.assertEqual(e.timestamp_utc,datetime.fromtimestamp(self.stamp,timezone.utc).isoformat())

    def test_unknown_dates_never_fabricated(self):
        for stamp in (0,-1,None,float('nan'),float('inf'),1e50,'123'):
            e=explorer.explain(live.SOURCE,live.APP,stamp)
            self.assertEqual((e.timestamp_utc,e.timestamp_kind,e.evidence_class),(None,'date_inconnue','N'))

    def test_unknown_category_not_promoted_to_observed(self):
        self.assertEqual(explorer.explain(live.SOURCE,'inconnu',self.stamp).evidence_class,'N')

    def test_counts_reconcile_with_filters(self):
        for filters in (history.Filters(),history.Filters(period="Aujourd'hui"),history.Filters(period=history.UNKNOWN_DATE),history.Filters(term='PRIVATE_PATH'),history.Filters(source=live.SOURCE)):
            with self.subTest(filters=filters):
                report=explorer.coverage(self.db,filters,self.today)
                self.assertEqual(report['records'],history.query_page(self.db,filters,today=self.today)[1])
                self.assertEqual(report['records'],report['dated']+report['undated'])
                self.assertEqual(report['records'],sum(sum(r['evidence'].values()) for r in report['sources']))
                self.assertFalse(report['continuous_coverage_known'])

    def test_source_extrema_are_not_coverage(self):
        report=explorer.coverage(self.db,history.Filters(),self.today)
        by={r['source_id']:r for r in report['sources']}
        self.assertEqual(by['live']['evidence']['O'],2)
        self.assertEqual(by['live']['first_utc'],datetime.fromtimestamp(self.stamp,timezone.utc).isoformat())
        self.assertEqual(by['live']['last_utc'],datetime.fromtimestamp(self.stamp+10,timezone.utc).isoformat())
        self.assertIsNone(by['jump_list']['first_utc']); self.assertEqual(by['jump_list']['undated'],1)
        self.assertIn('pas une observation continue',explorer.coverage_text(report))
        self.assertNotIn('PRIVATE',str(report))

    def test_aggregate_matches_evidence_for_repeated_sources_and_dates(self):
        fixtures=[(live.SOURCE,live.APP,self.stamp+.1),(live.SOURCE,live.APP_GONE,self.stamp+.2),
                  (live.SOURCE,'inconnu',0),(sources.SRC_JUMPLIST+' suffix','x',self.stamp),
                  ('custom','x',1e50),(details.VLC,details.CAT_MEDIA,self.stamp-10)]
        for i,(src,cat,stamp) in enumerate(fixtures): self.insert('batch-'+str(i),src,cat,stamp)
        report=explorer.coverage(self.db,history.Filters(),self.today)
        expected={}
        with connection(self.db,readonly=True) as con:
            for src,cat,stamp in con.execute('SELECT source,category,event_time FROM events'):
                ev=explorer.explain(src,cat,stamp)
                rec=expected.setdefault(ev.source_id,{'O':0,'D':0,'I':0,'N':0})
                rec[ev.evidence_class]+=1
        self.assertEqual({r['source_id']:r['evidence'] for r in report['sources']},expected)
        self.assertEqual(report['records'],12)

    def test_export_only_aggregate_no_dates_or_raw_strings(self):
        self.assertEqual(explorer.export_aggregate(self.db,self.out,history.Filters(term='private'),self.today),6)
        raw=self.out.read_text(); data=json.loads(raw)
        self.assertNotIn('private',raw.casefold()); self.assertNotIn('2026',raw)
        self.assertNotIn('first_utc',raw); self.assertNotIn('last_utc',raw)
        self.assertEqual(data['format'],explorer.FORMAT); self.assertEqual(data['records'],6)

    def test_cancel_during_scan_preserves_destination(self):
        self.out.write_text('old'); attempts=iter([False,False,True])
        with self.assertRaises(history.ExportCancelled):
            explorer.export_aggregate(self.db,self.out,history.Filters(),cancelled=lambda:next(attempts,True))
        self.assertEqual(self.out.read_text(),'old'); self.assertEqual(list(self.root.glob('.orbit-export-*')),[])

    def test_failed_replace_preserves_destination_and_cleans_temp(self):
        self.out.write_text('old')
        with patch.object(explorer.os,'replace',side_effect=OSError('synthetic')):
            with self.assertRaises(OSError): explorer.export_aggregate(self.db,self.out,history.Filters())
        self.assertEqual(self.out.read_text(),'old'); self.assertEqual(list(self.root.glob('.orbit-export-*')),[])

    def test_refuse_hardlink_alias_or_wrong_extension(self):
        try: os.link(self.db,self.out)
        except OSError:
            # Wrong extension must still be rejected on filesystems without links.
            with self.assertRaises(ValueError): explorer.export_aggregate(self.db,self.db,history.Filters())
            return
        with self.assertRaises(ValueError): explorer.export_aggregate(self.db,self.out,history.Filters())
        self.assertEqual(explorer.coverage(self.db,history.Filters())['records'],6)

    def test_redirected_destination_guard_before_read(self):
        with patch.object(sources,'local_non_redirected_path',return_value=False),patch.object(explorer,'coverage') as read:
            with self.assertRaises(ValueError): explorer.export_aggregate(self.db,self.out,history.Filters())
            read.assert_not_called()
        self.assertFalse(self.out.exists())

    def test_missing_database_does_not_create(self):
        missing=self.root/'missing.db'
        with self.assertRaises(FileNotFoundError): explorer.export_aggregate(missing,self.out,history.Filters())
        self.assertFalse(missing.exists()); self.assertFalse(self.out.exists())

    def test_wal_guard_refuses_delete_without_publication(self):
        with connection(self.db,existing=True) as con: con.execute('PRAGMA journal_mode=DELETE')
        with self.assertRaises(RuntimeError): explorer.export_aggregate(self.db,self.out,history.Filters(),require_wal=True)
        self.assertFalse(self.out.exists())

    def test_no_database_mutation(self):
        before=self.db.read_bytes()
        explorer.coverage(self.db,history.Filters()); explorer.export_aggregate(self.db,self.out,history.Filters())
        self.assertEqual(before,self.db.read_bytes())
