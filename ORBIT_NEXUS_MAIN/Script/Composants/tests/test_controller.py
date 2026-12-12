"""Contrôleur sans Qt : logique déterministe et dépendances injectées."""
import unittest
from unittest.mock import Mock
from orbit.core.controller import Collector, Command


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.session = Mock()
        self.session.poll.return_value = 1
        self.usage = Mock()
        self.foreground = Mock(return_value=None)
        self.path = 'old.db'
        self.scan = Mock(return_value=2)
        self.full_scan = Mock(return_value=3)
        self.c = Collector(db_path=lambda: self.path, foreground_fn=self.foreground,
                           session_factory=lambda: self.session, usage=self.usage,
                           scan_fn=self.scan, full_scan_fn=self.full_scan,
                           clock=lambda: 0, logger=Mock())

    def test_inactive_tick_never_observes(self):
        self.assertEqual(self.c.tick().added, 0)
        self.foreground.assert_not_called()
        self.session.poll.assert_not_called()

    def test_start_stop_and_restart_interrupt_sampling(self):
        self.c.handle(Command.START)
        self.assertTrue(self.c.enabled)
        self.assertEqual(self.c.tick().added, 1)
        self.c.handle(Command.STOP)
        self.assertFalse(self.c.enabled)
        self.c.tick()
        self.foreground.assert_called_once()
        self.c.handle(Command.START)
        self.assertTrue(self.c.enabled)
        self.assertEqual(self.usage.interrupt.call_count, 3)

    def test_database_provider_followed_after_switch(self):
        self.c.handle(Command.START)
        self.c.tick()
        self.path = 'new.db'
        self.c.handle(Command.INTERRUPT)
        self.c.tick()
        self.assertEqual([x.args[0] for x in self.session.poll.call_args_list], ['old.db','new.db'])
        self.assertEqual(self.c.scan_one('recent'), 2)
        self.scan.assert_called_once_with('recent','new.db')
        self.assertEqual(self.c.scan_all(), 3)
        self.full_scan.assert_called_once_with('new.db')

    def test_unavailable_threshold_and_recovery(self):
        def unavailable(*,on_unavailable):
            on_unavailable()
        self.foreground.side_effect = unavailable
        self.c.handle(Command.START)
        self.c.tick(now=100)
        self.assertFalse(self.c.tick(now=159.9).state_changed)
        self.assertTrue(self.c.tick(now=160).state_changed)
        self.assertTrue(self.c.unavailable)
        self.assertEqual(self.c.failures,0)
        self.foreground.side_effect = None
        self.assertTrue(self.c.tick(now=161).state_changed)
        self.assertFalse(self.c.unavailable)

    def test_error_on_write_counts_and_stops_after_five(self):
        self.session.poll.side_effect = OSError('locked')
        self.c.handle(Command.START)
        for i in range(4):
            self.assertFalse(self.c.tick().stopped)
            self.assertTrue(self.c.enabled)
        self.assertTrue(self.c.tick().stopped)
        self.assertFalse(self.c.enabled)
        self.assertTrue(self.c.error)
        self.assertEqual(self.c.failures,5)
        self.c.tick()
        self.assertEqual(self.session.poll.call_count,5)
        self.c.handle(Command.START)
        self.assertFalse(self.c.error)
        self.assertEqual(self.c.failures,0)

    def test_clear_delegates_usage(self):
        self.c.handle(Command.CLEAR_USAGE)
        self.usage.clear.assert_called_once()

    def test_usage_write_error_recovers_without_inventing_time(self):
        self.c.handle(Command.START)
        self.usage.sample.side_effect = [OSError('écriture impossible'), None]
        self.assertTrue(self.c.tick().state_changed)
        self.assertTrue(self.c.error)
        self.assertEqual(self.c.failures, 1)
        self.assertEqual(self.usage.interrupt.call_count, 2)
        result = self.c.tick()
        self.assertTrue(result.state_changed)
        self.assertFalse(self.c.error)
        self.assertEqual(self.c.failures, 0)
        self.assertEqual(result.added, 1)
