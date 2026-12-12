"""Consent-scoped Chrome history with actual SQLite fixtures; no personal profiles."""
import json
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch, Mock
from orbit.collectors import details
from orbit.core import chrome_sync as sync, history, storage
from orbit.core.db import connection
from orbit.core.privacy import Rules
from scripts import validate_copy

URL='https://Example.test:8443/films/%C3%A9?v=private-marker#chapter'
TITLE='Titre de page privé'
STAMP=1700000000


class Precision(unittest.TestCase):
    def setUp(self):
        t=TemporaryDirectory(); self.addCleanup(t.cleanup)
        self.root=Path(t.name); self.db=self.root/'orbit.db'; self.source=self.root/'History'
        storage.migrate_db(self.db)
        with connection(self.source) as c:
            c.execute('CREATE TABLE urls(id INTEGER PRIMARY KEY,url TEXT,title TEXT)')
            c.execute('CREATE TABLE visits(id INTEGER PRIMARY KEY,url INTEGER,visit_time INTEGER,transition INTEGER)')
            c.executemany('INSERT INTO urls VALUES(?,?,?)', [(1,URL,TITLE),(2,'https://excluded.example.test/private?token=hidden','Titre innocent'),(3,'https://user:password@example.test/x','Secret'),(4,'file:///C:/test','Fichier')])
            c.executemany('INSERT INTO visits VALUES(?,?,?,0)', [(i,i,details.EPOCH_US+STAMP*1_000_000+i) for i in range(1,5)])

    def rows(self):
        with connection(self.db,readonly=True) as c:
            return c.execute('SELECT target_path,display_name,event_time,shortcut_path FROM events WHERE source=? ORDER BY id',(details.CHROME,)).fetchall()

    def sync(self,precision=sync.DOMAIN,**kw):
        return details.chrome_sync_import(self.db,self.source,Rules(),now=STAMP+5,precision=precision,domains=('excluded.example.test',),**kw)

    def test_domain_default_never_contains_title_or_details(self):
        self.assertEqual(self.sync().inserted,1)
        row=self.rows()[0]; self.assertEqual(row[:2],('https://example.test','example.test'))
        self.assertNotIn('private-marker',repr(row)); self.assertNotIn(TITLE,repr(row))

    def test_full_snapshot_exact_and_excluded_by_hostname_not_title(self):
        raw=self.source.read_bytes(); cache=details.ChromeCache()
        first=self.sync(sync.FULL,cache=cache)
        self.assertEqual((first.found,first.inserted,first.ignored),(4,1,3))
        row=self.rows()[0]; self.assertEqual(row[:2],(URL,TITLE)); self.assertAlmostEqual(row[2],STAMP+0.000001,places=5)
        self.assertEqual(self.sync(sync.FULL,cache=cache).inserted,0)
        self.assertEqual(self.source.read_bytes(),raw)

    def test_path_mode_drops_query_and_fragment(self):
        self.assertEqual(self.sync(sync.PATH).inserted,1)
        self.assertEqual(self.rows()[0][:2],('https://Example.test:8443/films/%C3%A9',TITLE))
        self.assertNotIn('private-marker',repr(self.rows()))

    def test_manual_full_uses_same_policy(self):
        result=details.chrome_import(self.db,self.source,Rules(),precision=sync.FULL,domains=('excluded.example.test',),now=STAMP+5)
        self.assertEqual(result.inserted,1); self.assertEqual(self.rows()[0][:2],(URL,TITLE))

    def test_mode_change_does_not_duplicate_or_rehydrate_old_visit(self):
        cache=details.ChromeCache(); self.sync(cache=cache); old=self.rows()[0]
        with connection(self.source) as c:
            c.execute('INSERT INTO visits VALUES(5,1,?,0)',(details.EPOCH_US+(STAMP+1)*1_000_000,))
        self.assertEqual(self.sync(sync.FULL,cache=cache).inserted,1)
        rows=self.rows(); self.assertEqual(rows[0],old); self.assertEqual(rows[1][:2],(URL,TITLE))
        self.assertEqual(storage.redact_chrome_history(self.db),1)
        self.assertEqual(self.sync(sync.FULL,cache=cache).inserted,0)
        self.assertTrue(all(r[:2]==('https://example.test','example.test') for r in self.rows()))

    def test_precision_change_invalidates_cached_snapshot(self):
        cache=details.ChromeCache(); self.sync(cache=cache)
        new=details.prepare_chrome(self.db,self.source,Rules(),domains=('excluded.example.test',),cache=cache,precision=sync.FULL)
        self.assertFalse(new.unchanged); self.assertNotEqual(new.scope,cache.scope)

    def test_full_urls_and_titles_searchable(self):
        self.sync(sync.FULL)
        for term in ('private-marker','Titre de page privé','films/%C3%A9'):
            rows,count,*_=history.query_page(self.db,history.Filters(term=term),now=STAMP+5)
            self.assertEqual(count,1); self.assertEqual(rows[0][0],URL)

    def test_forget_domain_blocks_reimport_even_with_title(self):
        self.sync(sync.FULL)
        self.assertEqual(storage.forget_chrome_domain(self.db,'example.test',now=STAMP+5),1)
        self.assertEqual(self.sync(sync.FULL).inserted,0); self.assertEqual(self.rows(),[])

    def test_diagnostic_copy_only_emits_counts(self):
        self.sync(sync.FULL); workspace=self.root/'diagnostic'; workspace.mkdir(); lines=[]
        validate_copy.validate(self.db,workspace,lines.append)
        text='\n'.join(lines)
        self.assertNotIn(URL,text); self.assertNotIn(TITLE,text); self.assertNotIn('private-marker',text)
        self.assertIn('1 traces',text)

    def test_url_filter_rejects_non_web_and_ambiguous_values(self):
        for raw in ('file:///C:/x','javascript:alert(1)','https://user:password@example.test/','https://example.test\\@other.test/','https://example.test/ x','https://example.test:bad','https://example.test/\nabc'):
            self.assertIsNone(details.chrome_url(raw,sync.FULL),raw)
        self.assertEqual(details.chrome_url(URL,sync.FULL),URL)

    def test_legacy_config_and_precision_require_valid_consent(self):
        path=self.root/'chrome_sync.json'
        path.write_text(json.dumps({'mode':'automatic','profile':'Default','domains':[],'consent_version':sync.CONSENT_VERSION,'consent_at':time.time()}))
        self.assertEqual(sync.load(self.root).precision,sync.DOMAIN)
        config=sync.Settings(sync.AUTOMATIC,'Default',(),sync.FULL); sync.save(self.root,config)
        self.assertEqual(sync.load(self.root),config)
        data=json.loads(path.read_text()); data['consent_at']=0; path.write_text(json.dumps(data))
        self.assertEqual(sync.load(self.root),sync.Settings(sync.MANUAL,'Default'))
        with self.assertRaises(ValueError): sync.Settings(precision='unknown')

    def test_explicit_open_only_and_refuses_credentials(self):
        from tests import qt_stubs
        from orbit.ui import main, chrome_controller, window_common
        dialog=Mock(Yes=1,No=2); dialog.question.return_value=2
        with patch.object(window_common,'QMessageBox',dialog),patch.object(main.os,'startfile',create=True) as opener:
            self.assertFalse(main.open_chrome_address(None,URL)); opener.assert_not_called()
            self.assertFalse(main.open_chrome_address(None,'https://user:pw@example.test/')); opener.assert_not_called()
            dialog.question.return_value=1
            self.assertTrue(main.open_chrome_address(None,URL)); opener.assert_called_once_with(URL)

    def test_auto_timer_forwards_precision_to_sync(self):
        from tests import qt_stubs
        from tests.test_chrome_sync import UiTests
        from orbit.ui import main, chrome_controller, window_common
        window=UiTests().window()
        window._chrome_schedule.reset(sync.Settings(sync.AUTOMATIC,'Default',(),sync.FULL))
        with patch.object(main.time,'monotonic',return_value=100):
            main.MainWindow.maybe_sync_chrome(window)
        _,run,_,_=window.submit_job.call_args.args
        with patch.object(sync.Settings,'path',return_value=self.source),patch.object(details,'chrome_sync_import',return_value=details.ImportResult(1,1,0)) as imported:
            run()
            self.assertEqual(imported.call_args.kwargs['precision'],sync.FULL)

    def test_full_setting_persists_only_after_consent(self):
        from tests import qt_stubs
        from tests.test_chrome_sync import UiTests
        from orbit.ui import main, chrome_controller, window_common
        from types import SimpleNamespace
        import os
        window=UiTests().window(sync.MANUAL)
        window.submit_maintenance=Mock()
        with patch.dict(os.environ,{'LOCALAPPDATA':str(self.root)}):
            path=sync.chrome_root()/'Default'/'History'; path.parent.mkdir(parents=True); path.touch()
            picker=SimpleNamespace(getOpenFileName=Mock(return_value=(str(path),'')))
            selection=[(sync.LABELS[sync.AUTOMATIC],True),(sync.PRECISION_LABELS[sync.FULL],True)]
            input_dialog=SimpleNamespace(getItem=Mock(side_effect=selection*2),getMultiLineText=Mock(return_value=('',True)))
            dialog=SimpleNamespace(Yes=1,No=2,question=Mock(side_effect=[2,1]))
            with patch.object(chrome_controller,'QInputDialog',input_dialog),patch.object(chrome_controller,'QFileDialog',picker),patch.object(chrome_controller,'QMessageBox',dialog),patch.object(storage,'DATA_DIR',self.root):
                main.MainWindow.configure_chrome_sync(window)
                window.submit_maintenance.assert_not_called()
                main.MainWindow.configure_chrome_sync(window)
                _,persist,complete,_=window.submit_maintenance.call_args.args
                persist(); complete(None)
                self.assertEqual(sync.load(self.root),sync.Settings(sync.AUTOMATIC,'Default',(),sync.FULL,True))
                self.assertEqual(window._chrome_schedule.config.precision,sync.FULL)
