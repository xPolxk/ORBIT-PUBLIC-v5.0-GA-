import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from scripts.odk_core.setup_display import SetupDisplay, frame
from scripts.odk_core.build_progress import ConsoleProgress, BuildProgress


class SetupDisplayTests(unittest.TestCase):
    def test_box_top_right_and_exact_values(self):
        lines=frame(80,10,66,2,7,['log'])
        self.assertEqual(lines[0].strip(),'01:06')
        self.assertEqual(lines[1].strip(),'02/07')
        self.assertEqual(len(lines[0]),79)
        self.assertEqual(lines[2],'log')

    def test_small_terminal_and_resize(self):
        self.assertEqual(frame(4,2,0,0,7,[]),['00:'])
        self.assertLessEqual(len(frame(10,4,0,0,7,[])),4)
        lines=frame(40,6,0,0,7,['a','b','c'*100])
        self.assertEqual(len(lines),5)
        self.assertEqual(lines[3],'b')
        self.assertEqual(len(lines[4]),39)

    def test_no_terminal_escape_for_redirected_output(self):
        stream=io.StringIO(); panel=SetupDisplay(stream)
        self.assertFalse(panel.open()); panel.close()
        self.assertEqual(stream.getvalue(),'')

    def test_tick_uses_actual_seconds_and_stages_and_restores(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'progress.json'; tracker=BuildProgress(path)
            clock=Mock(return_value=100); restore=Mock(); stream=io.StringIO()
            panel=SetupDisplay(stream,size=lambda:(80,20),enable=lambda _:restore)
            view=ConsoleProgress(path,clock=clock,panel=panel)
            self.assertIn('00:00',stream.getvalue()); self.assertIn('00/07',stream.getvalue())
            clock.return_value=101; view.poll()
            self.assertIn('00:01',stream.getvalue())
            before=stream.getvalue(); view.poll(); self.assertEqual(before,stream.getvalue())
            tracker.emit(2,'EN_COURS'); view.poll(); self.assertIn('02/07',stream.getvalue())
            tracker.emit(2,'ECHEC'); view.poll(); self.assertIn('ECHEC',stream.getvalue())
            tracker.emit(6,'OK'); view.poll(); self.assertIn('07/07',stream.getvalue())
            view.close(); view.close(); restore.assert_called_once()
            self.assertIn('\x1b[?1049l',stream.getvalue()); self.assertIn('[7/7 étapes]',stream.getvalue().split('\x1b[?1049l')[-1])

    def test_unavailable_panel_keeps_original_logging(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'progress.json'; output=Mock()
            panel=SetupDisplay(io.StringIO(),enable=lambda _:None)
            view=ConsoleProgress(path,panel=panel,output=output)
            BuildProgress(path).emit(1,'OK'); view.poll(); view.close()
            output.assert_called_once(); self.assertIn('[2/7 étapes]',output.call_args.args[0])

    def test_display_failure_restores_terminal(self):
        stream=io.StringIO(); restore=Mock()
        panel=SetupDisplay(stream,size=Mock(side_effect=OSError),enable=lambda _:restore)
        self.assertTrue(panel.open()); self.assertFalse(panel.tick(0,0,7))
        restore.assert_called_once(); self.assertIn('\x1b[?1049l',stream.getvalue())
