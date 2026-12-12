import contextlib
import io
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch
from scripts.public_release import setup_gui, layout

class NativePublicUI(unittest.TestCase):
    def test_native_install_success_after_backend_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            public=Path(tmp);dest=public/'target';output=io.StringIO()
            def run(source,destination,emit):
                self.assertEqual(source,public);self.assertEqual(destination,dest)
                emit('copy','Test',1,3);emit('backend','Runtime',7,7)
                return dest,dest/'ORBIT.exe'
            with patch.object(setup_gui,'os',SimpleNamespace(name='nt')),patch.object(setup_gui,'install',side_effect=run),contextlib.redirect_stdout(output):
                self.assertEqual(setup_gui.native_install(public,str(dest)),0)
            events=[json.loads(line) for line in output.getvalue().splitlines()]
            self.assertEqual([x['kind'] for x in events],['copy','backend','success'])
            self.assertEqual(events[-1]['dest'],str(dest))
    def test_native_backend_failure_cannot_emit_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            public=Path(tmp);output=io.StringIO()
            with patch.object(setup_gui,'os',SimpleNamespace(name='nt')),patch.object(setup_gui,'install',side_effect=RuntimeError('test')),contextlib.redirect_stdout(output):
                self.assertEqual(setup_gui.native_install(public,str(public)),1)
            self.assertEqual([json.loads(line)['kind'] for line in output.getvalue().splitlines()],['error'])
    def test_candidate_requires_approved_splash_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);files={}
            for name in ('Setup.exe','ODK/ODK.exe','Script/Launchers/ORBIT.exe','Script/Composants/app.py'):
                p=root/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(b'fixture');files[name]={'bytes':p.stat().st_size,'sha256':layout.digest(p)}
            (root/layout.MANIFEST).write_text(json.dumps({'format':1,'candidate':'PUBLIC-BIS.3','files':files}))
            with self.assertRaisesRegex(ValueError,'Animation'):layout.inventory(root)
    def test_native_probe_does_not_run_on_developer_tree(self):
        # Import via scripts package without depending on cwd's script import.
        import sys
        from unittest.mock import Mock
        with patch.dict(sys.modules,{'odk':Mock()}):
            from scripts import odk_gui_check
            self.assertFalse(odk_gui_check.check_public_setup(Path('developer')))
