import io
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from scripts.odk_core.process import execute
from scripts.odk_core.build_progress import ConsoleProgress
from scripts.odk_core.setup_display import SetupDisplay
from scripts import build_windows

class LiveOutputTests(unittest.TestCase):
    def test_output_is_delivered_before_child_finishes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); marker=root/'ack'; lines=[]
            code="import pathlib,time; p=pathlib.Path('ack'); print('début',flush=True); end=time.monotonic()+4;\nwhile not p.exists() and time.monotonic()<end: time.sleep(.02)\nassert p.exists(); print('fin',end='',flush=True)"
            def receive(line):
                lines.append(line)
                if line=='début': marker.touch()
            env=dict(os.environ,PYTHONIOENCODING='utf-8',PYTHONUTF8='1')
            status,rc,raw,_=execute([sys.executable,'-c',code],root,env,6,threading.Event(),on_line=receive)
            self.assertEqual((status,rc),('OK',0)); self.assertEqual(lines,['début','fin']); self.assertEqual(raw,'début\nfin')
    def test_streams_failure_without_duplicate_output(self):
        log=io.StringIO()
        with self.assertRaises(RuntimeError):
            build_windows.run_stage('Probe',[sys.executable,'-c',"print('unique'); raise SystemExit(4)"],log)
        self.assertEqual(log.getvalue().splitlines().count('unique'),1)
    def test_live_lines_in_panel_and_restored_transcript(self):
        with tempfile.TemporaryDirectory() as tmp:
            out=io.StringIO(); panel=SetupDisplay(out,enable=lambda _:lambda:None,size=lambda:(80,10))
            view=ConsoleProgress(Path(tmp)/'progress.json',panel=panel)
            view.feed('PyInstaller: étape\x1b[2J'); view.poll(); view.close()
            self.assertIn('PyInstaller: étape[2J',out.getvalue()); self.assertNotIn('étape\x1b',out.getvalue())
    def test_fallback_outputs_lines(self):
        lines=[]; view=ConsoleProgress(Path('missing'),output=lambda line,**kw:lines.append(line))
        view.feed('one'); view.feed('two'); self.assertEqual(lines,['one','two'])
