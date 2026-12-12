"""Contracts introduced by the independent audit, not a native Qt qualification."""
import ast
import collections
import json
from io import BytesIO
from pathlib import Path
import stat
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
import zipfile

from tests import qt_stubs
from orbit.ui import main, window_common, navigation_model
from scripts.odk_core.config import ROOT, VERSION
from scripts.odk_core.report import version_of_app
from scripts import verify_portable_start as portable, odk, setup_modular
from scripts.rd_modulaire import payload


class ArchitectureContracts(unittest.TestCase):
    def test_controller_ownership_and_no_unintended_shadow(self):
        owners = collections.defaultdict(list)
        for cls in main.MainWindow.__mro__:
            if cls.__module__.startswith('orbit.ui.'):
                for name, value in cls.__dict__.items():
                    if callable(value):
                        owners[name].append(cls.__name__)
        self.assertEqual({name: classes for name, classes in owners.items() if len(classes) > 1}, {
            'configure_vlc_auto': ['CollectionMixin', 'WorkspaceMixin'],
            'configure_steam_auto': ['CollectionMixin', 'WorkspaceMixin'],
        })
        self.assertEqual(owners['maybe_sync_chrome'], ['ChromeSyncMixin'])
        self.assertEqual(owners['refresh_table'], ['HistoryMixin'])
        self.assertEqual(owners['export_csv'], ['DataActionsMixin'])
        self.assertEqual(owners['submit_job'], ['CollectionMixin'])
        self.assertEqual(owners['import_details'], ['InspectionMixin'])

    def test_layer_boundaries(self):
        qt_exceptions = []
        for layer in ('core', 'collectors'):
            for path in (ROOT / 'orbit' / layer).rglob('*.py'):
                for node in ast.walk(ast.parse(path.read_text(encoding='utf-8-sig'))):
                    modules = ([node.module or ''] if isinstance(node, ast.ImportFrom)
                               else [alias.name for alias in node.names] if isinstance(node, ast.Import) else [])
                    for mod in modules:
                        self.assertFalse(mod.startswith('orbit.ui'), str(path.relative_to(ROOT)))
                        if mod.startswith('PySide6'):
                            qt_exceptions.append((path.relative_to(ROOT).as_posix(), mod))
        # VLC Qt INI compatibility adapter; intentionally deferred, no new Qt coupling.
        self.assertEqual(qt_exceptions, [('orbit/collectors/details.py', 'PySide6.QtCore')])

    def test_navigation_without_qt(self):
        code = """import sys
from orbit.ui.navigation_model import moved_order, grouped_order
assert moved_order(['Tout','files','archive'], {'files'}, 'archive','Tout') == ['archive','files','Tout']
assert grouped_order(['web','archive','Tout']) == ['Tout','archive','web']
assert 'PySide6' not in sys.modules
"""
        subprocess.run([sys.executable, '-c', code], cwd=ROOT, check=True, timeout=10)
        self.assertEqual(navigation_model.normalized_order('web,web', ['Tout','web']), ['Tout','web'])

    def test_hidden_tabs_hint_survives_sidebar_mode(self):
        for collapsed in (False, True):
            self.assertIn('onglets masqués', navigation_model.sidebar_tooltip('Paramètres', 'settings', collapsed))
        self.assertEqual(navigation_model.sidebar_tooltip('Archives', 'archive', False), 'Archives')
        self.assertEqual(navigation_model.sidebar_tooltip('Internet', 'web', True), 'Internet')

    def test_known_runtime_hashes_are_bounded(self):
        known = '_internal/Qt.dll'
        expected = {known: 'a'*64}
        with patch.object(setup_modular, 'native_inventory', return_value={known: 'b'*64, '_internal/private.db': 'c'*64}):
            evidence = odk.runtime_difference(setup_modular, payload, ROOT, expected)
        self.assertEqual(evidence['runtime_expected_sha256'], 'a'*64)
        self.assertEqual(evidence['runtime_observed_sha256'], 'b'*64)
        self.assertNotIn('private.db', str(evidence))
        with patch.object(setup_modular, 'native_inventory', return_value={known: 'private value'}):
            evidence = odk.runtime_difference(setup_modular, payload, ROOT, expected)
        self.assertNotIn('runtime_observed_sha256', evidence)
        self.assertNotIn('private value', str(evidence))

    def test_barrier_released_after_reader_failure(self):
        reader = Mock()
        reader.invalidate.side_effect = RuntimeError('synthetic reader failure')
        action = Mock()
        window = SimpleNamespace(worker_idle=lambda: True, _manual_reader=reader,
                                 status=Mock(), _modal_barrier=False)
        wrapped = window_common.modal_barrier(action)
        with self.assertRaises(RuntimeError):
            wrapped(window)
        self.assertFalse(window._modal_barrier)
        action.assert_not_called()
        reader.invalidate.side_effect = None
        wrapped(window)
        action.assert_called_once_with(window)
        self.assertFalse(window._modal_barrier)

    def test_versions_consistent(self):
        manifest = json.loads((ROOT / 'docs/QUALIFICATION_MANIFEST.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['odk_version'], VERSION)
        self.assertEqual(manifest['version'], version_of_app(ROOT))
        self.assertIn('ODK ' + VERSION, (ROOT/'README.md').read_text(encoding='utf-8').splitlines()[1])

    def test_archive_rejects_nonregular_and_private_paths(self):
        for name, mode in [('file.dll', stat.S_IFLNK), ('dir/file. ', stat.S_IFREG), ('LPT9.txt', stat.S_IFREG), ('a//b', stat.S_IFREG)]:
            with self.subTest(name=name):
                buffer = BytesIO()
                member = zipfile.ZipInfo(name)
                member.create_system = 3
                member.external_attr = (mode | 0o600) << 16
                with zipfile.ZipFile(buffer, 'w') as archive:
                    archive.writestr(member, b'x')
                with zipfile.ZipFile(buffer) as archive, self.assertRaises(ValueError):
                    portable.archive_members(archive)
