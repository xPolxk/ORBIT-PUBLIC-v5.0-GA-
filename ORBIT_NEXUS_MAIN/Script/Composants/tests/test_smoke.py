"""Test de fumée : la construction de MainWindow ne doit lever aucune
exception, avec ou sans écran de démarrage — ce qui aurait détecté une
erreur de câblage (mauvais nombre d'arguments, attribut mal nommé...)
introduite par l'intégration du splash screen dans app.py.

Comme pour test_migration.py, ceci utilise qt_stubs (aucune interface Qt
réelle n'est dessinée) : ça valide la logique Python, pas le rendu visuel
réel, qui reste à vérifier sur Windows.

DATA_DIR/DB_PATH/CONFIG_PATH sont redirigés vers un dossier temporaire pour
que le test ne touche jamais le vrai %LOCALAPPDATA%\\WindowsActivityExplorer
de la machine qui l'exécute.
"""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from types import SimpleNamespace

from tests import qt_stubs  # noqa: F401  (doit précéder l'import de app)
from orbit.ui import main as app
from orbit.core import storage


class MainWindowSmokeTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        for key in ("DATA_DIR", "DB_PATH", "CONFIG_PATH"):
            self.addCleanup(setattr, storage, key, getattr(storage, key))
        for name in ("scan_recent_lnk", "scan_recentdocs_registry", "scan_jumplists"):
            patcher = patch.object(app.sources, name, return_value=0)
            patcher.start()
            self.addCleanup(patcher.stop)
        storage.DATA_DIR = Path(self.tmpdir)
        storage.DB_PATH = storage.DATA_DIR / "activity.db"
        storage.CONFIG_PATH = storage.DATA_DIR / "settings.json"

    def tearDown(self):
        shutil.rmtree(self.tmpdir)

    def test_mainwindow_builds_without_splash(self):
        w = app.MainWindow(splash=None)
        self.assertIsNotNone(w)

    def test_mainwindow_builds_with_a_splash_like_object(self):
        calls = []

        class FakeSplash:
            def set_step(self, label, index):
                calls.append((label, index))

        w = app.MainWindow(splash=FakeSplash())
        self.assertIsNotNone(w)
        # Les 5 étapes réelles doivent avoir été rapportées, dans l'ordre.
        self.assertEqual([c[1] for c in calls], [1, 2, 3, 4, 5])
        self.assertTrue(all(isinstance(c[0], str) and c[0] for c in calls))

    def test_constructor_defers_scans_and_history_queries(self):
        from orbit.core import history
        with patch.object(history,'query_page',side_effect=AssertionError('GUI startup query')) as query:
            w=app.MainWindow()
        query.assert_not_called()
        for name in ('scan_recent_lnk','scan_recentdocs_registry','scan_jumplists'):
            getattr(app.sources,name).assert_not_called()
        self.assertIsNone(w._displayed_filters)

    def test_default_filters_match_real_combo_boxes(self):
        from orbit.core import history
        w = app.MainWindow()
        filters = w.active_filters()
        self.assertEqual(filters.scope, history.SCOPE_RECENT)
        self.assertEqual(filters.source, 'Tout')
        self.assertEqual(filters.reliability, 'Tout')
        w.scope_filter.setCurrentIndex(1)
        self.assertEqual(w.active_filters().scope, history.SCOPE_ARCHIVE)

    def test_consent_controls_start_and_stop(self):
        from tests.controller_fixture import live_window
        from orbit.core.controller import Command
        w = live_window()
        w.collector.handle(Command.STOP)
        w.stop_live = lambda **kwargs: app.MainWindow.stop_live(w, **kwargs)
        dialog = SimpleNamespace(Yes=1, No=2, question=Mock(return_value=2))
        from orbit.ui import collection_controller
        with patch.object(collection_controller, 'QMessageBox', dialog):
            app.MainWindow.toggle_live(w)
            self.assertFalse(w.collector.enabled)
            w.live_timer.start.assert_not_called()
            dialog.question.return_value = 1
            app.MainWindow.toggle_live(w)
            self.assertTrue(w.collector.enabled)
            w.live_timer.start.assert_called_once_with(1000)
            app.MainWindow.toggle_live(w)
            self.assertFalse(w.collector.enabled)
            w.live_timer.stop.assert_called_once()
            self.assertEqual(dialog.question.call_count, 2)


if __name__ == "__main__":
    unittest.main()
