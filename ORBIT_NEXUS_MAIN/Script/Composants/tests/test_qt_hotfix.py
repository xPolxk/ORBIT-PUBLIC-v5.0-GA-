"""Regressions for the Windows 2.13 real-Qt preflight failure."""
import io
import contextlib
from types import SimpleNamespace
import logging
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from tests import qt_stubs
from orbit.ui import workspace
from orbit.collectors import details, sources
from orbit import selftest
from scripts import build_windows
from scripts.odk_core.report import safe_evidence, parse_metrics


class StrictSettings:
    Status = workspace.QSettings.Status
    Format = workspace.QSettings.Format
    def __init__(self, value=None, error=None):
        self.data = {}
        self.error = self.Status.NoError if error is None else error
        self.items = value
    def value(self, key, default=None, **kwargs):
        return self.items if key == 'RecentsMRL/list' else self.data.get(key, default)
    def contains(self, key): return key == 'RecentsMRL/list'
    def setFallbacksEnabled(self, flag): pass
    def setValue(self, key, value): self.data[key] = value
    def status(self): return self.error
    def sync(self): pass


class QtContractTests(unittest.TestCase):
    def test_scoped_settings_consent_and_persistence(self):
        config = StrictSettings()
        self.assertFalse(hasattr(config, 'NoError'))
        for key in (workspace.AUTO_KEY, workspace.VLC_KEY):
            workspace.persist(config, key, 'accepted-v1')
            self.assertTrue(workspace.enabled(config, key))
        config.error = config.Status.AccessError
        self.assertFalse(workspace.enabled(config, workspace.AUTO_KEY))
        self.assertIsNone(workspace.steam_setting(config))
        with self.assertRaises(OSError): workspace.persist(config, workspace.AUTO_KEY, '')

    def test_steam_scoped_enum_and_path(self):
        config = StrictSettings()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'steamapps'; path.mkdir()
            config.setValue(workspace.STEAM_KEY, 'accepted-v1:'+str(path))
            self.assertEqual(workspace.steam_setting(config), path)
            config.error = config.Status.FormatError
            self.assertIsNone(workspace.steam_setting(config))

    def test_vlc_real_contract_not_legacy_alias(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'vlc-qt-interface.ini'; path.write_text('fixture', encoding='utf-8')
            config=StrictSettings(['file:///C:/Films/Sample.mp4'])
            with patch('PySide6.QtCore.QSettings', return_value=config) as ctor:
                # Explicit scoped enum attributes, no permissive alias fallback.
                ctor.Format=StrictSettings.Format; ctor.Status=StrictSettings.Status
                batch=details.prepare_vlc(path,sources.Rules())
                self.assertEqual(batch.found,1)
                self.assertEqual(len(batch.rows),1)
                ctor.assert_called_with(str(path), StrictSettings.Format.IniFormat)
                config.error=config.Status.FormatError
                with self.assertRaises(ValueError): details.prepare_vlc(path,sources.Rules())


class CleanupTests(unittest.TestCase):
    def test_owned_log_closed_before_temp_cleanup_on_failure(self):
        logger=logging.getLogger('WindowsActivityExplorer.sources')
        old=list(logger.handlers)
        handler=None
        with self.assertRaisesRegex(AttributeError,'primary'):
            with selftest._test_directory() as tmp:
                handler=logging.FileHandler(Path(tmp)/'activity.log')
                logger.addHandler(handler)
                raise AttributeError('primary')
        self.assertIsNone(handler.stream)
        self.assertEqual(logger.handlers,old)
        self.assertFalse(Path(tmp).exists())

    def test_cleanup_never_masks_primary(self):
        with patch.object(selftest.tempfile,'TemporaryDirectory') as factory:
            factory.return_value.name='synthetic'
            factory.return_value.cleanup.side_effect=PermissionError('locked')
            with self.assertRaises(AttributeError) as err:
                with selftest._test_directory(): raise AttributeError('Qt failure')
            self.assertIn('PermissionError',str(err.exception.__notes__))
            self.assertEqual(str(err.exception),'Qt failure')

    def test_cleanup_only_failure_still_fails_gate(self):
        with patch.object(selftest.tempfile,'TemporaryDirectory') as factory:
            factory.return_value.cleanup.side_effect=PermissionError('locked')
            with self.assertRaises(PermissionError):
                with selftest._test_directory(): pass


class PreflightTests(unittest.TestCase):
    def test_source_preflight_requires_report_and_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            candidate=Path(tmp)/'source.probe'; report=candidate.with_suffix('.selftest.txt')
            log=io.StringIO(); command=['python','app.py']
            with contextlib.redirect_stdout(io.StringIO()), patch.object(build_windows.subprocess,'run',return_value=subprocess.CompletedProcess([],1,b'')) as run:
                with self.assertRaisesRegex(RuntimeError,'Autotest sources échoué'):
                    build_windows.run_selftest(candidate,log,command=command,label='Autotest sources')
                self.assertEqual(run.call_args.args[0],command+['--selftest',str(report)])
                run.return_value=subprocess.CompletedProcess([],0,b'')
                with self.assertRaisesRegex(RuntimeError,'Rapport positif'):
                    build_windows.run_selftest(candidate,log,command=command,label='Autotest sources')
                report.write_text('Autotest terminé : code 0',encoding='utf-8')
                build_windows.run_selftest(candidate,log,command=command,label='Autotest sources')

    def test_evidence_only_last_stage_and_tests_before_preflight(self):
        raw=('=== Tests automatisés ===\nFile "orbit/core/worker.py", line 73\nRuntimeError: simulated\n'
             'Ran 404 tests in 10s\n\nOK (skipped=2)\n'
             '=== Autotest sources : Qt réel hors écran, base temporaire ===\n'
             'File "orbit/ui/workspace.py", line 29\nAttributeError: Qt failure\n')
        result=safe_evidence('build',raw)
        self.assertEqual(result['last_stage'],'Autotest sources')
        self.assertEqual(result['error_types'],['AttributeError'])
        self.assertEqual(result['frames'],[{'file':'orbit/ui/workspace.py','line':29}])
        self.assertEqual(parse_metrics('build',raw),{'tests':404,'skipped':2})

    def test_build_stops_before_packaging_when_native_preflight_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with patch.object(build_windows,'os',SimpleNamespace(name='nt')), \
                    patch.object(build_windows,'run_stage') as stage, \
                    patch.object(build_windows,'source_hash',return_value='source'), \
                    patch.object(build_windows,'harness_hash',return_value='tests'), \
                    patch.object(build_windows.setup_cache,'dependencies',return_value={}), \
                    patch.object(build_windows,'new_workspace',return_value=root/'attempt'), \
                    patch.object(build_windows,'run_selftest',side_effect=RuntimeError('preflight failed')) as probe:
                with self.assertRaisesRegex(RuntimeError,'preflight failed'):
                    build_windows.build(io.StringIO(),root)
                self.assertEqual(probe.call_args.kwargs['label'],'Autotest sources')
                self.assertNotIn('Compilation PyInstaller',[call.args[0] for call in stage.call_args_list])

    def test_selftest_failure_detail_reaches_odk_local_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            candidate=Path(tmp)/'ORBIT.exe'
            candidate.with_suffix('.selftest.txt').write_text('AttributeError: Qt failure',encoding='utf-8')
            log=io.StringIO(); output=io.StringIO()
            with contextlib.redirect_stdout(output), patch.object(build_windows.subprocess,'run',return_value=subprocess.CompletedProcess([],1,b'')):
                with self.assertRaises(RuntimeError): build_windows.run_selftest(candidate,log)
            self.assertIn('AttributeError: Qt failure',log.getvalue())
            self.assertEqual(safe_evidence('build',output.getvalue())['error_types'],['AttributeError'])
