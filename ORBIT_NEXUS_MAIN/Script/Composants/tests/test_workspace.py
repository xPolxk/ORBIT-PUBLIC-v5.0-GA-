import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from tests import qt_stubs
from orbit.ui import workspace as w, main
from orbit.collectors import details, sources
from scripts.odk_core.report import gpu_permission_denied
from scripts.odk_core.gui import display_state

class Config:
    def __init__(self): self.values={}; self.error=w.QSettings.Status.NoError
    def value(self,key,default=None): return self.values.get(key,default)
    def setValue(self,key,value): self.values[key]=value
    def sync(self): pass
    def status(self): return self.error

class WorkspaceTests(unittest.TestCase):
    def test_explicit_versioned_consent_only(self):
        c=Config()
        for val in (None,True,'true','accepted-v0',''):
            c.values[w.AUTO_KEY]=val; self.assertFalse(w.enabled(c,w.AUTO_KEY))
        w.persist(c,w.AUTO_KEY,'accepted-v1'); self.assertTrue(w.enabled(c,w.AUTO_KEY))
        c.error=w.QSettings.Status.AccessError; self.assertFalse(w.enabled(c,w.AUTO_KEY))
    def test_unknown_and_settings_cannot_be_hidden(self):
        c=Config(); w.persist(c,w.HIDDEN_KEY,'media,games,settings,unknown')
        self.assertEqual(w.hidden_tabs(c,['media','games','Tout']),{'media','games'})
    def test_persistence_error_raised(self):
        c=Config(); c.error=w.QSettings.Status.AccessError
        with self.assertRaises(OSError): w.persist(c,w.AUTO_KEY,'accepted-v1')
    def test_hiding_current_tab_returns_to_settings(self):
        c=Config(); o=SimpleNamespace(_workspace_items={'games':'Steam','media':'VLC'},_workspace_active='games',update_workspace_controls=Mock(),set_nav=Mock())
        with patch.object(w.preferences,'settings',return_value=c): w.WorkspaceMixin.change_hidden_tabs(o,{'games','settings'})
        self.assertEqual(o._hidden_tabs,{'games'}); o.set_nav.assert_called_once_with('settings')
        self.assertEqual(w.hidden_tabs(c,o._workspace_items),{'games'})
    def test_hidden_nav_does_not_open_tab(self):
        o=SimpleNamespace(_hidden_tabs={'media'},nav_buttons={'media':Mock(),'settings':Mock()},pages=Mock(),workspace_page=object())
        main.MainWindow.set_nav(o,'media'); self.assertEqual(o.current_view,'settings'); o.pages.setCurrentWidget.assert_called_once_with(o.workspace_page)
    def test_declined_autostart_does_not_persist(self):
        o=SimpleNamespace(_auto_journal=False)
        with patch.object(w,'QMessageBox',SimpleNamespace(Yes=1,No=2,question=Mock(return_value=2))),patch.object(w,'persist') as save:
            w.WorkspaceMixin.configure_auto_journal(o)
        save.assert_not_called(); self.assertFalse(o._auto_journal)
    def test_auto_setting_does_not_start_current_session(self):
        c=Config(); o=SimpleNamespace(_auto_journal=False,update_workspace_controls=Mock(),status=Mock(),start_live_authorized=Mock())
        with patch.object(w,'QMessageBox',SimpleNamespace(Yes=1,No=2,question=Mock(return_value=1))),patch.object(w.preferences,'settings',return_value=c): w.WorkspaceMixin.configure_auto_journal(o)
        self.assertTrue(w.enabled(c,w.AUTO_KEY)); o.start_live_authorized.assert_not_called()
    def test_authorized_start_still_respects_pause(self):
        o=SimpleNamespace(collector=SimpleNamespace(enabled=False),_collection_paused=True,submit_job=Mock())
        main.MainWindow.start_live_authorized(o); o.submit_job.assert_not_called()
    def test_visibility_independent_of_collection(self):
        o=SimpleNamespace(_auto_journal=True,_vlc_auto=True,_workspace_items={'media':'VLC'},_hidden_tabs={'media'},_auto_button=Mock(),_vlc_button=Mock(),nav_buttons={'media':Mock()},_visibility_buttons={'media':Mock()})
        w.WorkspaceMixin.update_workspace_controls(o); o.nav_buttons['media'].setVisible.assert_called_once_with(False); self.assertTrue(o._vlc_auto)
    def test_gpu_permission_distinguished(self):
        self.assertTrue(gpu_permission_denied('FullyQualifiedErrorId : UnauthorizedAccess'))
        self.assertFalse(gpu_permission_denied('ParserError'))
        self.assertFalse(gpu_permission_denied('FakeUnauthorizedAccessValue'))
    def test_partial_status_readable(self):
        self.assertIn('Partiel',display_state('tests','NON_EXECUTE'))
        self.assertEqual(display_state('gpu','NON_EXECUTE'),'Non exécuté')

class VlcTests(unittest.TestCase):
    def fixture(self):
        from orbit.core.reference_sync import ReferenceReader
        import time
        o=SimpleNamespace(_vlc_auto=True,_steam_path=None,_steam_next=0.,_temporary_storage=False,collector=SimpleNamespace(enabled=True),_collection_paused=False,_quitting=False,_session_ending=False,_pending_stop=False,_pending_scan=None,_worker=SimpleNamespace(busy=False),_modal_barrier=False,_vlc_next=0.,submit_job=Mock(return_value=True),_vlc_status=Mock(),_steam_status=Mock(),view_paused=False,current_view='history',refresh_table=Mock(),_reference_reader=ReferenceReader())
        o.reference_allowed=lambda: w.WorkspaceMixin.reference_allowed(o)
        o.reference_path=lambda source: w.WorkspaceMixin.reference_path(o,source)
        self.addCleanup(self.close_reader,o._reference_reader)
        return o
    def close_reader(self,reader):
        import time
        deadline=time.monotonic()+2
        while reader.worker.busy and time.monotonic()<deadline: reader.poll(); time.sleep(.005)
        reader.close()
    def poll(self,o):
        import time
        deadline=time.monotonic()+2
        while o._reference_reader.worker.busy and time.monotonic()<deadline:
            w.WorkspaceMixin.maybe_sync_vlc(o); time.sleep(.005)
        w.WorkspaceMixin.maybe_sync_vlc(o)
    def test_disabled_paused_stopped_or_busy_does_not_schedule(self):
        for key,value in [('_vlc_auto',False),('_temporary_storage',True),('_collection_paused',True),('_quitting',True),('_pending_stop',True),('_modal_barrier',True),('_pending_scan','manual')]:
            o=self.fixture(); setattr(o,key,value); w.WorkspaceMixin.maybe_sync_vlc(o); self.assertIsNone(o._reference_reader.request); o.submit_job.assert_not_called()
        o=self.fixture(); o.collector.enabled=False; w.WorkspaceMixin.maybe_sync_vlc(o); self.assertIsNone(o._reference_reader.request)
        o=self.fixture(); o._worker.busy=True; w.WorkspaceMixin.maybe_sync_vlc(o); self.assertIsNone(o._reference_reader.request)
    def test_import_only_when_changed_and_refresh(self):
        o=self.fixture()
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'vlc-qt-interface.ini'; path.write_text('fixture')
            def batch(*_): return details.ReferenceBatch(((path.read_text(),),),1,0)
            with patch.object(w,'vlc_path',return_value=path),patch.object(details,'prepare_vlc',side_effect=batch),patch.object(details,'commit_references',return_value=details.ImportResult(1,1,0)) as write:
                w.WorkspaceMixin.maybe_sync_vlc(o); self.poll(o)
                _,run,complete,_=o.submit_job.call_args.args
                complete(run()); o.refresh_table.assert_called_once_with(keep=True)
                w.WorkspaceMixin.maybe_sync_vlc(o); self.assertEqual(o.submit_job.call_count,1)
                o._vlc_next=0; w.WorkspaceMixin.maybe_sync_vlc(o); self.poll(o); self.assertEqual(write.call_count,1); self.assertEqual(o.submit_job.call_count,1)
                path.write_text('fixture changed'); o._vlc_next=0; w.WorkspaceMixin.maybe_sync_vlc(o); self.poll(o); _,run,complete,_=o.submit_job.call_args.args; complete(run()); self.assertEqual(write.call_count,2)
    def test_read_failure_masks_private_exception(self):
        o=self.fixture()
        with patch.object(w,'vlc_path',return_value=Path('private')),patch.object(details,'prepare_vlc',side_effect=OSError('PRIVATE')):
            w.WorkspaceMixin.maybe_sync_vlc(o); self.poll(o)
            o.submit_job.assert_not_called(); self.assertIn('indisponible',o._vlc_status.setText.call_args.args[0]); self.assertNotIn('PRIVATE',str(o._vlc_status.setText.call_args))
    def test_disable_resets_cache(self):
        c=Config(); o=self.fixture(); o.update_workspace_controls=Mock()
        with patch.object(w.preferences,'settings',return_value=c): w.WorkspaceMixin.set_vlc_auto(o,False)
        self.assertFalse(o._vlc_auto); self.assertFalse(w.enabled(c,w.VLC_KEY)); self.assertEqual(o._reference_reader.revision,1)


class ReferenceFairnessTests(unittest.TestCase):
    fixture=VlcTests.fixture
    close_reader=VlcTests.close_reader
    poll=VlcTests.poll

    def test_overdue_steam_not_starved_by_slow_vlc(self):
        o=self.fixture(); o._steam_path=Path('steamapps'); o._vlc_next=10.; o._steam_next=0.
        calls=[]
        def read(source):
            def run(*_): calls.append(source); return details.ReferenceBatch((),0,0)
            return run
        with patch.object(w,'vlc_path',return_value=Path('vlc-qt-interface.ini')),patch.object(details,'prepare_vlc',side_effect=read('VLC')),patch.object(details,'prepare_steam',side_effect=read('Steam')):
            w.WorkspaceMixin.maybe_sync_vlc(o)
            self.assertEqual(o._reference_reader.request.source,'Steam')
            self.poll(o)
            self.assertIn('Steam',calls)
            # While a writer callback is pending, the fixture's Mock does not
            # actually mark the writer busy; the next read may be VLC.
            self.poll(o)
            self.assertIn('VLC',calls)

    def test_invalidation_clears_stale_status_for_both_sources(self):
        o=self.fixture(); o._steam_path=Path('steamapps')
        w.WorkspaceMixin.invalidate_reference_reads(o)
        self.assertIn('en attente',o._vlc_status.setText.call_args.args[0])
        self.assertIn('en attente',o._steam_status.setText.call_args.args[0])
        self.assertEqual(o._reference_reader.revision,1)

    def test_failed_reference_defers_from_completion(self):
        o=self.fixture()
        with patch.object(w,'vlc_path',return_value=Path('vlc-qt-interface.ini')),patch.object(details,'prepare_vlc',side_effect=OSError('synthetic')):
            w.WorkspaceMixin.maybe_sync_vlc(o)
            # An old deadline from a long-running read must not immediately
            # restart it when the error is consumed.
            o._vlc_next=0.
            self.poll(o)
            import time
            self.assertGreater(o._vlc_next,time.monotonic()+55)
            self.assertIsNone(o._reference_reader.request)
