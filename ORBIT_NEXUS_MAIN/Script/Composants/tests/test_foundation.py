"""Foundation: deterministic session transitions and stable navigation."""
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace
from tests import qt_stubs
from orbit.ui.navigation import normalized_order, moved_order
from orbit.ui.workspace import WorkspaceMixin
from orbit.core.controller import Collector, Command
from orbit.core.session_guard import desktop_observable
from orbit.core.usage import Usage
from orbit.collectors.live import Observation


class SessionTests(unittest.TestCase):
    def make(self, allowed):
        self.foreground = Mock(return_value=Observation(1,2,'C:/app.exe',created=9))
        self.session = Mock(); self.session.poll.return_value=1
        self.factory=Mock(return_value=self.session)
        self.usage=Mock()
        c=Collector(db_path=lambda:'fake', foreground_fn=self.foreground, session_factory=self.factory,
                    usage=self.usage,scan_fn=Mock(),full_scan_fn=Mock(),clock=lambda:0,logger=Mock(),session_allowed_fn=allowed)
        c.handle(Command.START)
        return c
    def test_locked_session_never_observes_or_polls(self):
        c=self.make(lambda:False)
        self.assertTrue(c.tick().state_changed); self.assertTrue(c.session_blocked)
        self.assertFalse(c.tick().state_changed)
        self.foreground.assert_not_called(); self.session.poll.assert_not_called()
        self.assertEqual(self.usage.interrupt.call_count,3)
    def test_lock_during_read_rejects_late_observation(self):
        c=self.make(Mock(side_effect=[True,False]))
        c.tick(); self.foreground.assert_called_once(); self.session.poll.assert_not_called()
        self.usage.sample.assert_not_called()
    def test_unknown_session_fails_closed(self):
        c=self.make(lambda:None); c.tick(); self.foreground.assert_not_called()
    def test_resume_new_observation_without_old_windows(self):
        c=self.make(Mock(side_effect=[True,True,False,True,True]))
        c.tick(); c.tick(); self.assertTrue(c.tick().state_changed)
        self.assertEqual(self.session.poll.call_count,2); self.assertEqual(self.factory.call_count,3)
        self.assertFalse(c.session_blocked)
    def test_native_unavailable_on_other_platform(self):
        with patch('orbit.core.session_guard.os',SimpleNamespace(name='posix')): self.assertIs(desktop_observable(),False)


class NavTests(unittest.TestCase):
    def test_unknown_and_new_keys(self):
        self.assertEqual(normalized_order('b,old,a',['a','b','c']),['b','a','c'])
    def test_invalid_order_defaults(self):
        for value in (None,1,'b,b','b,,a'):
            self.assertEqual(normalized_order(value,['a','b']),['a','b'])
    def test_move_preserves_hidden_slots(self):
        self.assertEqual(moved_order(['a','hidden','b','c'],{'hidden'},'c','a'),['c','hidden','a','b'])
    def test_hidden_or_settings_cannot_be_dragged(self):
        for source,target in [('b','a'),('a','settings'),('a','a')]:
            self.assertEqual(moved_order(['a','b','c'],{'b'},source,target),['a','b','c'])
    def test_failed_persistence_never_changes_order(self):
        o=SimpleNamespace(_workspace_items={'a':'A','b':'B'},_nav_order=['a','b'],apply_nav_order=Mock())
        with patch('orbit.ui.workspace.persist',side_effect=OSError),patch('orbit.ui.workspace.QMessageBox'):
            self.assertFalse(WorkspaceMixin.change_nav_order(o,['b','a']))
        self.assertEqual(o._nav_order,['a','b']); o.apply_nav_order.assert_not_called()
    def test_invalid_order_rejected(self):
        o=SimpleNamespace(_workspace_items={'a':'A','b':'B'})
        self.assertFalse(WorkspaceMixin.change_nav_order(o,['a','a']))
    def test_keyboard_skips_hidden(self):
        o=SimpleNamespace(_nav_order=['a','b','c'],_hidden_tabs={'b'},move_nav=Mock(return_value=True))
        self.assertTrue(WorkspaceMixin.move_nav_step(o,'a',1)); o.move_nav.assert_called_once_with('a','c')
        self.assertFalse(WorkspaceMixin.move_nav_step(o,'c',1))

class ProgressTests(unittest.TestCase):
    def test_stage_reports_real_completion_and_failure(self):
        from scripts.odk_core.build_progress import BuildProgress, read_progress
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/'progress.json'; tracker=BuildProgress(path)
            with tracker.stage(2): self.assertEqual(read_progress(path),(2,'EN_COURS'))
            self.assertEqual(read_progress(path),(2,'OK'))
            with self.assertRaises(RuntimeError):
                with tracker.stage(3): raise RuntimeError('private')
            self.assertEqual(read_progress(path),(3,'ECHEC')); self.assertNotIn('private',path.read_text())
    def test_console_heartbeat_and_no_private_text(self):
        from scripts.odk_core.build_progress import BuildProgress, ConsoleProgress, read_progress
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/'progress.json'; tracker=BuildProgress(path); clock=Mock(return_value=0); output=Mock()
            view=ConsoleProgress(path,clock=clock,output=output)
            tracker.emit(4,'EN_COURS'); view.poll(); view.poll(); self.assertEqual(output.call_count,1)
            clock.return_value=6; view.poll(); self.assertEqual(output.call_count,2)
            self.assertIn('[4/7 étapes]',output.call_args.args[0]); self.assertNotIn(tmp,output.call_args.args[0])
            path.write_text('{"index": 0, "state":"PRIVATE"}'); self.assertIsNone(read_progress(path)); view.poll(); self.assertEqual(output.call_count,2)

class HistoricalInventoryTests(unittest.TestCase):
    def test_inventory_bound_is_explicit(self):
        from orbit.collectors import sources
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            for i in range(6): (root/f'private-{i}.lnk').write_text('sample')
            with patch.object(sources,'recent_directory',return_value=root),patch.object(sources,'INVENTORY_LIMIT',3):
                text=sources.recent_inventory()
            self.assertIn('3 éléments, 3 raccourcis',text); self.assertIn('Inventaire partiel',text); self.assertNotIn('private',text)
    def test_inventory_rejects_directory_as_shortcut(self):
        from orbit.collectors import sources
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            root=Path(tmp); (root/'private.lnk').mkdir()
            with patch.object(sources,'recent_directory',return_value=root): text=sources.recent_inventory()
            self.assertIn('1 dates illisibles',text); self.assertIn('inconnues',text)
