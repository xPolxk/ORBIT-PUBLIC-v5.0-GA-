"""Failure/ownership contracts for startup and asynchronous settings."""
import json
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from types import SimpleNamespace
from tests import qt_stubs
from tests.test_maintenance import Bridge
from orbit.ui import main, collection_controller, chrome_controller, window_common
from orbit.core import startup, storage, chrome_sync
from orbit.core.privacy import Rules
from orbit.core.db import connection
from orbit.collectors import sources, details


class StartupTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name); self.db=self.root/'activity.db'; self.cfg=self.root/'settings.json'
        for patcher in (patch.multiple(storage,DATA_DIR=self.root,DB_PATH=self.db,CONFIG_PATH=self.cfg),patch.object(sources,'watched_directories',return_value=[])):
            patcher.start(); self.addCleanup(patcher.stop)
        old=sources.EXCLUSIONS; self.addCleanup(setattr,sources,'EXCLUSIONS',old)

    def test_prepare_default_and_no_second_migration_in_window(self):
        (self.root/'exclusions.txt').write_text('app:secret.exe')
        storage.save_idle_minutes(6)
        prepared=startup.prepare()
        self.assertFalse(prepared.temporary); self.assertEqual(prepared.idle_minutes,6)
        self.assertEqual(prepared.rules,Rules.parse('app:secret.exe'))
        self.assertEqual(storage.backup_info(self.db),(0,0,1))
        with patch.object(startup,'prepare',side_effect=AssertionError('second prepare')):
            window=main.MainWindow(prepared_startup=prepared)
        self.assertEqual(window._idle_minutes,6); self.assertFalse(window.collector.enabled)

    def test_missing_configured_db_no_default_creation(self):
        missing=self.root/'missing'/'activity.db'; self.cfg.write_text(json.dumps({'db_path':str(missing)}))
        before=self.cfg.read_bytes()
        with self.assertRaises(startup.StorageUnavailable): startup.prepare()
        self.assertFalse(self.db.exists()); self.assertFalse(missing.exists()); self.assertEqual(self.cfg.read_bytes(),before)
        self.assertEqual(storage.DB_PATH,self.db)

    def test_explicit_session_fallback_never_replaces_config(self):
        missing=self.root/'missing'/'activity.db'; self.cfg.write_text(json.dumps({'db_path':str(missing)})); before=self.cfg.read_bytes()
        prepared=startup.prepare(startup.Selection())
        self.assertTrue(prepared.temporary); self.assertEqual(self.cfg.read_bytes(),before)
        self.assertTrue(self.db.exists()); self.assertFalse(missing.exists())
        window=main.MainWindow(prepared_startup=prepared)
        self.assertTrue(window._temporary_storage); self.assertFalse(window.collector.enabled)

    def test_configured_existing_disappears_before_migration(self):
        folder=self.root/'external'; folder.mkdir(); existing=folder/'activity.db'
        with patch.object(storage,'DB_PATH',existing): storage.ensure_db()
        self.cfg.write_text(json.dumps({'db_path':str(existing)})); before=self.cfg.read_bytes()
        original=storage.ensure_db
        def disappear(path):
            self.assertEqual(path,existing); existing.unlink(); original(path)
        with patch.object(storage,'ensure_db',side_effect=disappear):
            with self.assertRaises(sqlite3.OperationalError): startup.prepare()
        self.assertFalse(existing.exists()); self.assertFalse(self.db.exists()); self.assertEqual(self.cfg.read_bytes(),before)
        self.assertEqual(storage.DB_PATH,self.db)

    def test_invalid_rules_stop_before_migration_and_config_is_preserved(self):
        (self.root/'exclusions.txt').write_text('invalid rule')
        with self.assertRaises(ValueError): startup.prepare()
        self.assertFalse(self.db.exists())

    def test_invalid_chrome_is_disabled(self):
        (self.root/'chrome_sync.json').write_text('bad')
        prepared=startup.prepare(); self.assertFalse(prepared.chrome_valid)
        self.assertEqual(prepared.chrome.mode,chrome_sync.MANUAL)

    def test_chosen_session_database_stays_existing_and_config_unchanged(self):
        folder=self.root/'selected'; folder.mkdir(); selected=folder/'activity.db'
        with patch.object(storage,'DB_PATH',selected): storage.ensure_db()
        prepared=startup.prepare(startup.Selection(selected))
        self.assertTrue(prepared.temporary); self.assertEqual(storage.DB_PATH,selected)
        self.assertFalse(self.cfg.exists()); self.assertFalse(self.db.exists())


class SettingsBridge(Bridge):
    edit_idle=main.MainWindow.edit_idle
    edit_exclusions=main.MainWindow.edit_exclusions
    confirm_exclusions=main.MainWindow.confirm_exclusions
    edit_wal=main.MainWindow.edit_wal
    confirm_wal=main.MainWindow.confirm_wal
    forget_chrome_domain=main.MainWindow.forget_chrome_domain
    confirm_forget_domain=main.MainWindow.confirm_forget_domain
    cleanup_chrome_temps=main.MainWindow.cleanup_chrome_temps
    confirm_cleanup_chrome=main.MainWindow.confirm_cleanup_chrome
    chrome_cleanup_allowed=main.MainWindow.chrome_cleanup_allowed
    maybe_sync_chrome=main.MainWindow.maybe_sync_chrome


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.w=SettingsBridge(); self.addCleanup(self.w.close)
        self.w._idle_minutes=0
        self.owner=threading.get_ident()
        self.dialog=SimpleNamespace(Yes=1,No=2,question=Mock(return_value=1),warning=Mock(),information=Mock())
        self.input=Mock(); self.input.getInt.return_value=(5,True); self.input.getMultiLineText.return_value=('app:demo.exe',True)
        self.input.getItem.return_value=('wal',True); self.input.getText.return_value=('example.test',True)
        for name,value in [('QMessageBox',self.dialog),('QInputDialog',self.input)]:
            for owner in (main, collection_controller, chrome_controller, window_common):
                if hasattr(owner,name):
                    p=patch.object(owner,name,value); p.start(); self.addCleanup(p.stop)

    def off_owner(self,*args):
        self.assertNotEqual(threading.get_ident(),self.owner)

    def test_idle_only_publishes_after_success(self):
        w=self.w; gate=threading.Event(); self.addCleanup(gate.set)
        def save(value): self.off_owner(); self.assertEqual(value,5); self.assertTrue(gate.wait(1))
        with patch.object(storage,'save_idle_minutes',side_effect=save):
            w.edit_idle(); self.assertEqual(w._idle_minutes,0); self.assertTrue(w._maintenance_active)
            gate.set(); w.drain()
        self.assertEqual(w._idle_minutes,5); self.assertFalse(w._maintenance_active)
        w.collector.usage.flush.assert_called_once()

    def test_idle_flush_error_refuses_setting_write(self):
        w=self.w; w.collector.usage.flush.side_effect=OSError('synthetic')
        with patch.object(storage,'save_idle_minutes') as save:
            w.edit_idle(); w.drain(); save.assert_not_called()
        self.assertEqual(w._idle_minutes,0); self.dialog.warning.assert_called_once()

    def test_exclusions_preview_owner_confirmation_and_worker_save(self):
        w=self.w; old=details.ChromeCache(); w._chrome_cache=old
        def read(): self.off_owner(); return ''
        def dialog(*args): self.assertEqual(threading.get_ident(),self.owner); return 'app:demo.exe',True
        self.input.getMultiLineText.side_effect=dialog
        with patch.object(storage,'read_privacy_rules',side_effect=read),patch.object(storage,'save_privacy_rules',side_effect=self.off_owner) as save:
            w.edit_exclusions(); w.drain(); save.assert_called_once_with('app:demo.exe')
        self.assertIsNot(w._chrome_cache,old); w.collector.usage.flush.assert_called_once()

    def test_wal_preview_and_save_off_owner(self):
        w=self.w
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/'activity.db'
            with patch.object(storage,'DB_PATH',db):
                storage.ensure_db()
                def change(path,enabled): self.off_owner(); self.assertEqual(path,db); self.assertTrue(enabled); return 'wal'
                with patch.object(storage,'configure_wal',side_effect=change) as configure:
                    w.edit_wal(); w.drain(); configure.assert_called_once_with(db,True)
        w.collector.usage.flush.assert_called_once(); self.input.getItem.assert_called_once()

    def test_forget_refused_after_preview_never_writes(self):
        self.dialog.question.return_value=2
        with patch.object(storage,'chrome_domain_count',return_value=3) as count,patch.object(storage,'forget_chrome_domain') as forget:
            self.w.forget_chrome_domain(); self.w.drain(); count.assert_called_once(); forget.assert_not_called()

    def test_forget_preview_and_delete_on_worker(self):
        def count(*args): self.off_owner(); return 4
        def forget(*args): self.off_owner(); return 4
        with patch.object(storage,'chrome_domain_count',side_effect=count),patch.object(storage,'forget_chrome_domain',side_effect=forget) as remove:
            self.w.forget_chrome_domain(); self.w.drain(); remove.assert_called_once()
        self.w.refresh_table.assert_called_once(); self.dialog.question.assert_called_once()

    def test_stale_preview_never_changes_new_database(self):
        with patch.object(storage,'configure_wal') as wal,patch.object(storage,'forget_chrome_domain') as forget:
            self.w.confirm_wal(Path('old.db'),'delete'); self.w.confirm_forget_domain(Path('old.db'),'example.test',4)
            wal.assert_not_called(); forget.assert_not_called(); self.dialog.question.assert_not_called()

    def test_temp_cleanup_rechecks_reader_and_confirmation(self):
        w=self.w; w._chrome_reader=SimpleNamespace(busy=True); w._chrome_request=None
        with patch.object(details,'owned_temp_orphans') as scan,patch.object(details,'cleanup_owned_temp') as clean:
            w.cleanup_chrome_temps(); scan.assert_not_called()
            w.confirm_cleanup_chrome((Path('synthetic'),)); clean.assert_not_called()
        self.dialog.question.assert_not_called()

    def test_temp_cleanup_two_worker_steps(self):
        w=self.w; candidates=(Path('synthetic'),)
        def scan(): self.off_owner(); return candidates
        def clean(paths): self.off_owner(); self.assertEqual(paths,candidates); return 1
        with patch.object(details,'owned_temp_orphans',side_effect=scan),patch.object(details,'cleanup_owned_temp',side_effect=clean) as cleanup:
            w.cleanup_chrome_temps(); w.drain(); cleanup.assert_called_once_with(candidates)
        self.dialog.question.assert_called_once()

    def test_automatic_chrome_does_not_start_during_maintenance(self):
        w=self.w; w._chrome_config_valid=True; w._maintenance_active=True; w._chrome_schedule=Mock()
        w.maybe_sync_chrome(); w._chrome_schedule.due.assert_not_called()


class StartupFlowTests(unittest.TestCase):
    def test_production_event_loop_keeps_startup_io_off_owner(self):
        # Execute main's actual boot orchestration, with stubbed Qt scheduling
        # but a real worker and gated I/O. Native Qt gate is in selftest.py.
        owner=threading.get_ident(); entered=threading.Event(); release=threading.Event()
        scheduled=[]; timers=[]; events=[]; state=object()
        class Timer:
            def __init__(self,parent):
                self.active=False; self.callback=None; timers.append(self)
                self.timeout=SimpleNamespace(connect=lambda fn:setattr(self,'callback',fn))
            def setInterval(self,_): pass
            def start(self): self.active=True
            def stop(self): self.active=False
            @staticmethod
            def singleShot(_,fn): scheduled.append(fn)
        window=Mock(); factory=Mock(return_value=window); splash=Mock()
        splash.fade_out.side_effect=lambda cb:cb()
        app=Mock(); app.primaryScreen.return_value=None
        lock=Mock(); lock.tryLock.return_value=True
        def prepare(selection):
            self.assertNotEqual(threading.get_ident(),owner); self.assertIsNone(selection)
            entered.set(); self.assertTrue(release.wait(2)); return state
        def event_loop():
            end=time.monotonic()+3
            while time.monotonic()<end:
                for fn in scheduled[:]: scheduled.remove(fn); fn()
                if entered.is_set() and not release.is_set():
                    factory.assert_not_called(); window.attach_worker.assert_not_called()
                    lock.unlock.assert_not_called(); events.append('owner responsive'); release.set()
                for timer in timers[:]:
                    if timer.active: timer.callback()
                if window.request_scan.called: return 0
                time.sleep(.005)
            raise AssertionError('boot orchestration timeout')
        app.exec.side_effect=event_loop
        self.addCleanup(release.set)
        with tempfile.TemporaryDirectory() as tmp, patch.object(main,'os',SimpleNamespace(name='nt')),patch.object(storage,'DATA_DIR',Path(tmp)),patch.object(main,'QApplication',return_value=app),patch.object(main,'QTimer',Timer),patch.object(main,'QLockFile',return_value=lock),patch.object(main,'SplashScreen',return_value=splash),patch.object(main,'MainWindow',factory),patch.object(main.startup,'prepare',side_effect=prepare),patch.object(main,'app_icon',return_value=None):
            self.assertEqual(main.main(),0)
        self.assertEqual(events,['owner responsive']); factory.assert_called_once_with(splash=splash,prepared_startup=state)
        window.attach_worker.assert_called_once(); window.request_scan.assert_called_once_with('manual')
        self.assertEqual([x.args[0] for x in app.setQuitOnLastWindowClosed.call_args_list],[False,True])

    def test_default_database_disappearing_is_not_recreated(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); db=root/'activity.db'; cfg=root/'settings.json'
            with patch.multiple(storage,DATA_DIR=root,DB_PATH=db,CONFIG_PATH=cfg):
                storage.ensure_db(); original=storage.ensure_db
                def disappear(path):
                    self.assertEqual(path,db); db.unlink(); original(path)
                with patch.object(storage,'ensure_db',side_effect=disappear):
                    with self.assertRaises(sqlite3.OperationalError): startup.prepare()
                self.assertFalse(db.exists())

class ChromeSettingsWorkerTests(unittest.TestCase):
    setUp = SettingsTests.setUp
    off_owner = SettingsTests.off_owner

    def prepare(self):
        w=self.w
        w._chrome_schedule=chrome_sync.Schedule()
        w._chrome_cache=details.ChromeCache()
        w._chrome_config_valid=True
        w.update_chrome_status=Mock(); w.sync_live_status=Mock()
        w.maybe_sync_chrome=Mock()
        self.input.getItem.side_effect=[(chrome_sync.LABELS[chrome_sync.AUTOMATIC],True),(chrome_sync.PRECISION_LABELS[chrome_sync.DOMAIN],True)]
        self.input.getMultiLineText.return_value=('example.test',True)
        root=Path(tempfile.mkdtemp(prefix='orbit-settings-test-'))
        self.addCleanup(__import__('shutil').rmtree,root)
        env=patch.dict('os.environ',{'LOCALAPPDATA':str(root)})
        env.start(); self.addCleanup(env.stop)
        selected=chrome_sync.chrome_root()/'Default'/'History'
        picker=patch.object(chrome_controller,'QFileDialog',SimpleNamespace(getOpenFileName=Mock(return_value=(str(selected),''))))
        picker.start(); self.addCleanup(picker.stop)
        return w, selected

    def test_chrome_path_validation_and_persistence_off_owner(self):
        w,selected=self.prepare(); gate=threading.Event(); self.addCleanup(gate.set)
        entered=threading.Event(); old=w._chrome_cache
        def check(path):
            self.off_owner(); self.assertEqual(Path(path),selected); entered.set(); self.assertTrue(gate.wait(1))
        def save(directory,config):
            self.off_owner(); self.assertEqual(config.domains,('example.test',))
        with patch.object(details,'checked_local',side_effect=check),patch.object(chrome_sync,'save',side_effect=save) as persist:
            main.MainWindow.configure_chrome_sync(w)
            self.assertTrue(entered.wait(1)); self.assertEqual(w._chrome_schedule.config.mode,chrome_sync.MANUAL)
            persist.assert_not_called(); self.assertIs(w._chrome_cache,old); gate.set(); w.drain()
            persist.assert_called_once()
        self.assertEqual(w._chrome_schedule.config.mode,chrome_sync.AUTOMATIC); self.assertIsNot(w._chrome_cache,old)

    def test_chrome_failed_path_validation_preserves_consent_and_no_save(self):
        w,_=self.prepare(); old=w._chrome_cache
        with patch.object(details,'checked_local',side_effect=OSError('private')),patch.object(chrome_sync,'save') as persist:
            main.MainWindow.configure_chrome_sync(w); w.drain(); persist.assert_not_called()
        self.assertEqual(w._chrome_schedule.config.mode,chrome_sync.MANUAL); self.assertIs(w._chrome_cache,old)
        self.dialog.warning.assert_called_once()

    def test_chrome_failed_save_does_not_publish_new_settings(self):
        w,_=self.prepare(); old=w._chrome_cache
        with patch.object(details,'checked_local'),patch.object(chrome_sync,'save',side_effect=OSError('private')):
            main.MainWindow.configure_chrome_sync(w); w.drain()
        self.assertEqual(w._chrome_schedule.config.mode,chrome_sync.MANUAL); self.assertIs(w._chrome_cache,old)
        self.dialog.warning.assert_called_once()
