"""Fenêtre simulée pour tester le vrai contrôleur et son adaptateur Qt."""
from types import SimpleNamespace
from unittest.mock import Mock
from orbit.core.controller import Collector, Command
from orbit.core import storage
from orbit.collectors import sources, live
import time


def live_window():
    session, usage = Mock(), Mock()
    session.poll.return_value = 0
    c = Collector(db_path=lambda: storage.DB_PATH,
                  foreground_fn=lambda **kwargs: live.foreground(**kwargs),
                  session_factory=lambda: session, usage=usage,
                  scan_fn=sources.run_scan, full_scan_fn=sources.run_all_scans,
                  clock=lambda: time.monotonic(), logger=sources.logger)
    c.handle(Command.START)
    usage.reset_mock()
    return SimpleNamespace(collector=c, status=Mock(), live_timer=Mock(),
        sync_live_status=Mock(), tray=None, isVisible=Mock(return_value=False),
        isMinimized=Mock(return_value=False), refresh_table=Mock(), refresh_automatic=Mock())
