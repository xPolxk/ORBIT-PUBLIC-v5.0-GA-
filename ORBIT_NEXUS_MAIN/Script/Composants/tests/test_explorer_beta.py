import json
import os
import sqlite3
import tempfile
import unittest
from datetime import date,datetime,timezone
from pathlib import Path
from unittest.mock import patch
from orbit.collectors import sources, details, live, explorer_preview
from orbit.collectors import process_metrics
from orbit.core import storage, analytics, explorer_workspace as w, explorer
from orbit.core.db import connection
from orbit.core.privacy import Rules
from tests.test_process_metrics import kernel


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name); self.db=self.root/'activity.db'; self.day=date(2026,12,7); self.t=datetime(2026,12,7,10).timestamp()
        storage.migrate_db(self.db)
        with connection(self.db) as con:
            for i,src,cat,stamp in [(1,live.SOURCE,live.APP,self.t),(2,details.CHROME,details.CAT_WEB,self.t+1),(3,sources.SRC_JUMPLIST+' secret',sources.CAT_REFERENCE,0),(4,'unknown','secret',self.t+2),(5,live.SOURCE,live.APP,self.t-86400)]:
                con.execute('INSERT INTO events(shortcut_path,target_path,event_time,source,category) VALUES(?,?,?,?,?)',(str(i),'PRIVATE',stamp,src,cat))
            con.executemany('INSERT INTO usage_spans(session,app,start,end) VALUES(?,?,?,?)',[('a','app.exe',self.t,self.t+60),('b','app.exe',self.t+30,self.t+90),('c','other.exe',self.t+80,self.t+100)])

    def test_day_summary_exact_and_no_raw_paths(self):
        r=w.day_report(self.db,self.day)
        self.assertEqual((r['records'],r['unknown_dates_global'],r['measured_seconds'],r['ambiguous_seconds']),(3,1,100,10))
        self.assertEqual(r['groups'],{('other','N'):1,('chrome','D'):1,('live','O'):1})
        self.assertFalse(r['continuous_coverage_known']); self.assertNotIn('PRIVATE',str(r)); self.assertNotIn('secret',str(r))
        self.assertEqual(sum(v for _,v in r['hours']),100)
    def test_limit_is_not_total(self):
        r=w.day_report(self.db,self.day,limit=1); self.assertEqual(len(r['events']),1); self.assertEqual(r['records'],3); self.assertTrue(r['limited'])
    def test_day_boundary_and_empty(self):
        r=w.day_report(self.db,date(2025,1,1)); self.assertEqual(r['records'],0); self.assertEqual(r['measured_seconds'],0)
        self.assertEqual(w.day_report(self.db,date(2026,12,6))['records'],1)
    def test_cancel(self):
        from orbit.core.history import QueryCancelled
        with self.assertRaises(QueryCancelled): w.day_report(self.db,self.day,cancelled=lambda:True)
    def test_compare_days_aggregate_only(self):
        previous=date(2026,12,6)
        r=w.compare_days(self.db,previous,self.day)
        self.assertEqual((r['first']['records'],r['second']['records']),(1,3))
        self.assertEqual((r['first']['measured_seconds'],r['second']['measured_seconds']),(0,100))
        self.assertEqual(r['second']['ambiguous_seconds'],10)
        self.assertEqual(r['unknown_dates_global'],1)
        self.assertFalse(r['continuous_coverage_known'])
        self.assertNotIn('events',r['first']); self.assertNotIn('PRIVATE',str(r)); self.assertNotIn('secret',str(r))
        self.assertIn('Observation locale · O : 1 → 1',w.comparison_text(r))
        self.assertIn('Chrome · D : 0 → 1',w.comparison_text(r))
        self.assertIn('restent inconnues',w.comparison_text(r))

    def test_compare_empty_and_invalid(self):
        r=w.compare_days(self.db,date(2025,1,1),date(2025,1,2))
        self.assertEqual((r['first']['records'],r['second']['records']),(0,0))
        for args in ((self.day,self.day),(self.day,date.max),('2026-12-07',self.day)):
            with self.assertRaises(ValueError): w.compare_days(self.db,*args)
        with self.assertRaises(ValueError): w.day_report(self.db,date.max)

    def test_compare_cancel(self):
        from orbit.core.history import QueryCancelled
        with self.assertRaises(QueryCancelled): w.compare_days(self.db,date(2026,12,6),self.day,cancelled=lambda:True)
        calls=iter([False,True])
        with self.assertRaises(QueryCancelled): w.compare_days(self.db,date(2026,12,6),self.day,cancelled=lambda:next(calls,True))

    def test_compare_shared_wal_snapshot(self):
        with connection(self.db) as c: c.execute('PRAGMA journal_mode=WAL')
        old=w._day_snapshot; calls=[]
        def read(con,day,limit,cancelled):
            value=old(con,day,limit,cancelled); calls.append(day)
            if len(calls)==1:
                with connection(self.db) as writer:
                    writer.execute("INSERT INTO events(shortcut_path,event_time,source) VALUES('later',?, 'test')",(self.t,))
            return value
        with patch.object(w,'_day_snapshot',side_effect=read):
            r=w.compare_days(self.db,date(2026,12,6),self.day)
        self.assertEqual(r['second']['records'],3)
        self.assertEqual(w.day_report(self.db,self.day)['records'],4)

    def test_nonrepresentable_dates_not_attributed(self):
        with connection(self.db) as c:
            for i,stamp in enumerate(('bad',float('inf'),253402300800,-1)):
                c.execute('INSERT INTO events(shortcut_path,event_time,source) VALUES(?,?,?)',(f'invalid{i}',stamp,'test'))
        self.assertEqual(w.day_report(self.db,self.day)['unknown_dates_global'],5)
        self.assertEqual(w.compare_days(self.db,date(2026,12,6),self.day)['unknown_dates_global'],5)

    def test_archive_rejects_spoofed_projection(self):
        out=self.root/'archive.db'; w.create_snapshot(self.db,out)
        with connection(out) as c:
            c.execute(f'DROP VIEW {w.VIEW}')
            c.execute(w.projection_sql().replace("THEN 'O'", "THEN 'D'"))
            with self.assertRaisesRegex(RuntimeError,'Définition'): w.verify_projection(c)

    def test_archive_report_read_only_and_labelled(self):
        out=self.root/'archive.db'; w.create_snapshot(self.db,out)
        before=out.read_bytes()
        report=w.day_report(out,self.day,archive=True)
        self.assertEqual(report['records'],3)
        self.assertIn('ARCHIVE EN LECTURE SEULE',w.day_text(report))
        self.assertEqual(out.read_bytes(),before)
        with connection(out) as c: c.execute(f'DROP VIEW {w.VIEW}')
        with self.assertRaises(RuntimeError): w.day_report(out,self.day,archive=True)

    def test_archive_report_rejects_wrong_version(self):
        out=self.root/'archive.db'; w.create_snapshot(self.db,out)
        with connection(out) as c: c.execute('PRAGMA user_version=999')
        with self.assertRaises(ValueError): w.day_report(out,self.day,archive=True)

    def test_archive_rejects_missing_projection(self):
        with connection(self.db) as c:
            with self.assertRaisesRegex(RuntimeError,'Définition'): w.verify_projection(c)

    def test_snapshot_full_rows_and_projection_match(self):
        out=self.root/'archive.db'; original=self.db.read_bytes()
        self.assertEqual(w.create_snapshot(self.db,out),(5,3))
        self.assertEqual(self.db.read_bytes(),original)
        with connection(self.db,readonly=True) as a, connection(out,readonly=True) as b:
            for table in ('events','usage_spans'):
                self.assertEqual(a.execute('SELECT * FROM '+table+' ORDER BY id').fetchall(),b.execute('SELECT * FROM '+table+' ORDER BY id').fetchall())
            for rid,src,cat,t in a.execute('SELECT id,source,category,event_time FROM events'):
                e=explorer.explain(src,cat,t)
                self.assertEqual(b.execute(f'SELECT source_id,evidence_class,timestamp_kind,timestamp_epoch FROM {w.VIEW} WHERE legacy_id=?',(rid,)).fetchone(),(e.source_id,e.evidence_class,e.timestamp_kind,t if t>0 else None))
            self.assertEqual(b.execute('PRAGMA user_version').fetchone()[0],1)
    def test_snapshot_no_duplicate_after_deletion(self):
        out=self.root/'archive.db'; w.create_snapshot(self.db,out)
        with connection(out) as c:
            c.execute('DELETE FROM events WHERE id=1'); self.assertEqual(c.execute(f'SELECT count(*) FROM {w.VIEW}').fetchone()[0],4)
    def test_no_overwrite_even_source(self):
        for path in (self.db,self.root/'existing.db'):
            if path!=self.db: path.write_bytes(b'old')
            before=path.read_bytes()
            with self.assertRaises(FileExistsError): w.create_snapshot(self.db,path)
            self.assertEqual(path.read_bytes(),before)
    def test_snapshot_wal_committed_rows(self):
        out=self.root/'archive.db'; writer=sqlite3.connect(self.db)
        try:
            writer.execute('PRAGMA journal_mode=WAL'); writer.execute("INSERT INTO events(shortcut_path,event_time,source) VALUES('wal',0,'test')"); writer.commit()
            self.assertEqual(w.create_snapshot(self.db,out),(6,3))
        finally: writer.close()
    def test_favorite_roundtrip_and_remove(self):
        path=self.root/'searches.json'; self.assertEqual(w.load_favorites(path),[])
        self.assertEqual(w.save_favorite(path,' café '),['café']); self.assertEqual(w.save_favorite(path,'café'),['café'])
        self.assertEqual(w.save_favorite(path,'100%'),['café','100%']); self.assertEqual(w.save_favorite(path,'café',remove=True),['100%'])
    def test_favorite_bad_file_not_overwritten(self):
        path=self.root/'searches.json'; path.write_text('{')
        with self.assertRaises(ValueError): w.save_favorite(path,'query')
        self.assertEqual(path.read_text(),'{')
    def test_favorite_limit(self):
        path=self.root/'searches.json'; path.write_text(json.dumps([str(i) for i in range(w.MAX_FAVORITES)]))
        with self.assertRaises(ValueError): w.save_favorite(path,'extra')
        self.assertEqual(len(w.load_favorites(path)),w.MAX_FAVORITES)


class PreviewTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.root=Path(tmp.name)
    def test_folder_nonrecursive_metadata_and_exclusion(self):
        (self.root/'secret.exe').write_bytes(b'private'); (self.root/'a.txt').write_bytes(b'123'); d=self.root/'nested'; d.mkdir(); (d/'child').write_bytes(b'private')
        r=explorer_preview.folder_preview(self.root,Rules.parse('app:secret.exe'))
        self.assertEqual(r['examined'],3); self.assertEqual(r['ignored'],1); self.assertEqual([v[:3] for v in r['rows']],[('a.txt','Fichier',3),('nested','Dossier',None)])
        self.assertNotIn('child',str(r)); self.assertNotIn('private',str(r)); self.assertEqual(explorer_preview.folder_preview(self.root,Rules(),limit=1)['examined'],1)
    def test_folder_skips_reparse_or_link(self):
        target=self.root/'target'; target.write_text('test'); link=self.root/'link'
        try: link.symlink_to(target)
        except OSError: self.skipTest('Création de lien indisponible.')
        self.assertEqual(explorer_preview.folder_preview(self.root,Rules())['ignored'],1)
    def browser(self,browser):
        path=self.root/('History' if browser=='Edge' else 'places.sqlite'); t=1_700_000_000_000_000
        with connection(path) as con:
            if browser=='Edge':
                con.execute('CREATE TABLE urls(id INTEGER,url TEXT)'); con.execute('CREATE TABLE visits(id INTEGER,url INTEGER,visit_time INTEGER,transition INTEGER)')
                con.executemany('INSERT INTO urls VALUES(?,?)',[(1,'https://example.com/PRIVATE'),(2,'https://excluded.com/PRIVATE'),(3,'file:///PRIVATE')]); con.executemany('INSERT INTO visits VALUES(?,?,?,?)',[(1,1,t+details.EPOCH_US,0),(2,2,t+details.EPOCH_US,0),(3,3,t+details.EPOCH_US,0),(4,1,t+details.EPOCH_US,3)])
            else:
                con.execute('CREATE TABLE moz_places(id INTEGER,url TEXT)'); con.execute('CREATE TABLE moz_historyvisits(id INTEGER,place_id INTEGER,visit_date INTEGER,visit_type INTEGER)')
                con.executemany('INSERT INTO moz_places VALUES(?,?)',[(1,'https://example.com/PRIVATE'),(2,'https://excluded.com/PRIVATE'),(3,'file:///PRIVATE')]); con.executemany('INSERT INTO moz_historyvisits VALUES(?,?,?,?)',[(1,1,t,1),(2,2,t,1),(3,3,t,1),(4,1,t,4)])
        return path
    def test_browser_adapters_aggregate_only(self):
        for browser in ('Edge','Firefox'):
            path=self.browser(browser); original=path.read_bytes(); r=explorer_preview.browser_preview(path,browser,Rules(),domains=('excluded.com',))
            self.assertEqual(r['days'],(('2023-11-14',1),)); self.assertEqual(r['examined'],3); self.assertEqual(r['ignored'],2)
            self.assertNotIn('PRIVATE',str(r)); self.assertNotIn('example.com',str(r)); self.assertEqual(path.read_bytes(),original)
            self.assertFalse(any(Path(str(path)+suffix).exists() for suffix in ('-wal','-shm','-journal')))
    def test_browser_refuses_sidecar_and_excluded_app(self):
        path=self.browser('Edge'); side=Path(str(path)+'-wal'); side.write_bytes(b'x')
        with self.assertRaises(ValueError): explorer_preview.browser_preview(path,'Edge',Rules())
        side.unlink()
        with self.assertRaises(ValueError): explorer_preview.browser_preview(path,'Edge',Rules.parse('app:msedge.exe'))
    def test_browser_partial_and_invalid_schema(self):
        path=self.browser('Firefox'); r=explorer_preview.browser_preview(path,'Firefox',Rules(),limit=1); self.assertTrue(r['limited'])
        path.unlink()
        with connection(path) as c: c.execute('CREATE VIEW moz_places AS SELECT 1')
        with self.assertRaises(ValueError): explorer_preview.browser_preview(path,'Firefox',Rules())
    def test_hardware_local_only(self):
        r=explorer_preview.hardware_preview(self.root); self.assertGreater(r['disk_total'],0); self.assertGreaterEqual(r['disk_free'],0); self.assertLessEqual(r['disk_free'],r['disk_total']); self.assertNotIn(str(self.root),str(r))
    def test_process_age_from_same_handle(self):
        k=kernel(); old=k.GetProcessTimes.side_effect
        def times(h,created,exited,kt,ut):
            old(h,created,exited,kt,ut)
            ticks=(11644473600+1700000000)*10_000_000
            created._obj.dwHighDateTime=ticks>>32; created._obj.dwLowDateTime=ticks&0xffffffff
            return True
        k.GetProcessTimes.side_effect=times
        r=process_metrics.read(10,'app.exe',Rules(),kernel=k,now=1700000015)
        self.assertEqual(r.age_seconds,15); k.CloseHandle.assert_called_once()

    def test_native_hardware_fields_unknown_vs_real(self):
        from unittest.mock import Mock
        k=Mock()
        def ram(ptr):
            value=ptr._obj; value.total=8192; value.available=4096; return True
        def power(ptr):
            value=ptr._obj; value.ac=1; value.flag=0; value.percent=70; return True
        k.GlobalMemoryStatusEx.side_effect=ram; k.GetSystemPowerStatus.side_effect=power
        r=explorer_preview.hardware_preview(kernel=k)
        self.assertEqual((r['ram_total'],r['ram_available'],r['battery_percent'],r['ac_connected']),(8192,4096,70,True))
        def unknown(ptr):
            ptr._obj.ac=255; ptr._obj.flag=128; ptr._obj.percent=255; return True
        k.GetSystemPowerStatus.side_effect=unknown; k.GlobalMemoryStatusEx.side_effect=None; k.GlobalMemoryStatusEx.return_value=False
        r=explorer_preview.hardware_preview(kernel=k)
        self.assertIsNone(r['battery_percent']); self.assertIsNone(r['ac_connected']); self.assertIsNone(r['ram_total'])

    def test_windows_reparse_fixture_never_read(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        entry=MagicMock(); entry.name='redirected'; entry.path=str(self.root/'redirected'); entry.stat.return_value=SimpleNamespace(st_mode=0o100644,st_file_attributes=0x400)
        scan=MagicMock(); scan.__enter__.return_value=iter([entry])
        with patch.object(explorer_preview.os,'scandir',return_value=scan):
            r=explorer_preview.folder_preview(self.root,Rules())
        self.assertEqual((r['rows'],r['ignored']),((),1)); entry.stat.assert_called_once_with(follow_symlinks=False)

    def test_system_sleep_wake_signals_are_metadata_only(self):
        from orbit.collectors import system_preview as system
        for provider,event in [('Microsoft-Windows-Kernel-Power',42),('Microsoft-Windows-Kernel-Power',107),('Microsoft-Windows-Power-Troubleshooter',1)]:
            xml=f'<Event xmlns="{system.NS[1:-1]}"><System><Provider Name="{provider}"/><EventID>{event}</EventID><Version>0</Version><Channel>System</Channel><TimeCreated SystemTime="2026-12-07T10:00:00Z"/></System><EventData>SECRET</EventData></Event>'
            row=system.parse_record(xml); self.assertIsNotNone(row); self.assertNotIn('SECRET',str(row)); self.assertEqual(row.logged_utc,'2026-12-07T10:00:00+00:00')
            self.assertIsNone(system.parse_record(xml.replace(provider,'Other provider')))
