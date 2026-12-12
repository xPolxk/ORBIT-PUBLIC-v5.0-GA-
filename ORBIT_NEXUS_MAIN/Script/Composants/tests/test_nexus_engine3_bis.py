"""NEXUS BIS contract: real engine call through the existing UI command.
Qt is mocked here; native packaged selftest independently checks the engine.
"""
from datetime import datetime
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from tests import qt_stubs
from orbit import __version__
from orbit.core import ENGINE_VERSION, intelligence, storage
from orbit.core.db import connection
from orbit.core.privacy import Rules
from orbit.collectors import sources, live, details
from orbit.ui import main
from scripts.rd_modulaire import payload


class NexusEngine3BIS(unittest.TestCase):
    def test_ui_preview_executes_real_engine_and_formats_provenance(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/'activity.db'; storage.migrate_db(db)
            t=datetime(2026,12,8,12).timestamp()
            with connection(db) as con:
                con.executemany('INSERT INTO events(shortcut_path,event_time,source,category,target_path,display_name) VALUES(?,?,?,?,?,?)',[
                    ('a',t,live.SOURCE,live.APP,r'C:\Synthetic\fixture.exe','fixture.exe'),
                    ('b',t-30,details.CHROME,details.CAT_WEB,'https://example.test','fixture')])
            window=Mock(); window._collection_paused=False; window.worker_idle.return_value=True
            with patch.object(storage,'DB_PATH',db),patch.object(sources,'EXCLUSIONS',Rules()),patch.object(main.QInputDialog,'getText',return_value=('tout 2026-12-08',True)):
                main.MainWindow.intelligence_workspace.__wrapped__(window)
            title,op,formatter=window._explorer_preview.call_args.args
            self.assertIn(ENGINE_VERSION,title)
            self.assertIs(formatter,intelligence.text)
            report=op(); self.assertEqual(report['current']['records'],2)
            self.assertEqual(report['current']['associations']['pairs'][0]['count'],1)
            self.assertIn('30.0 s',formatter(report)); self.assertIn('ni causalité',formatter(report))
            self.assertNotIn('associations',intelligence.aggregate(report)['current'])
            window.submit_maintenance.assert_not_called()

    def test_payload_contains_new_engine_and_distinct_app_version(self):
        root=Path(__file__).resolve().parents[1]
        files=payload.read_files(root,source=True)
        self.assertIn('orbit/core/correlation.py',files)
        self.assertIn(b'3.0.0-rc4',files['orbit/core/__init__.py'])
        self.assertEqual(__version__,'5.0.0-rc3')
        self.assertEqual(ENGINE_VERSION,'3.0.0-rc4')
        self.assertIn(b'5.0.0-rc3',files['orbit/__init__.py'])
