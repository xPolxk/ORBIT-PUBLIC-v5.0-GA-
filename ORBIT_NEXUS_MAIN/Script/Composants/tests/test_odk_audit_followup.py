"""Regression tests for the audited temporary-directory finalization."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from scripts import odk

class CleanupTests(unittest.TestCase):
    def test_normal_cleanup(self):
        result={}
        with odk.diagnostic_workspace(result) as name:
            self.assertTrue(Path(name).is_dir())
        self.assertFalse(Path(name).exists())
        self.assertIs(result['temp_cleanup_incomplete'],False)

    def test_locked_cleanup_finalizes_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); (root/'orbit').mkdir(); (root/'orbit'/'__init__.py').write_text('__version__ = "2.11.0-dev1"')
            (root/'app.py').write_text('# test'); (root/'requirements.txt').write_text('')
            with tempfile.TemporaryDirectory() as owned:
                class Locked:
                    name=owned
                    def cleanup(self): raise PermissionError('PRIVATE PATH')
                def execute(args,*a,**kw):
                    if str(args[1]).endswith('app.py'):
                        Path(args[-1]).write_text('Autotest terminé : code 0',encoding='utf-8'); return 'OK',0,'',.1
                    return 'OK',0,'Ran 1 test in 0.1s\n\nOK\n',.1
                with patch.object(odk.tempfile,'TemporaryDirectory',return_value=Locked()), patch.object(odk,'execute',side_effect=execute):
                    report=odk.run(root,'confidentialite')
                self.assertTrue(report['finished']); self.assertEqual(report['status'],'PARTIEL')
                self.assertTrue(report['temp_cleanup_incomplete']); self.assertTrue(all(s['status']=='OK' for s in report['steps']))
                saved=(root/odk.REPORT).read_text(encoding='utf-8'); self.assertEqual(json.loads(saved),report)
                self.assertNotIn(owned,saved); self.assertNotIn('PRIVATE PATH',saved)

    def test_failed_step_not_masked_by_cleanup_warning(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as owned:
            root=Path(tmp); (root/'orbit').mkdir(); (root/'orbit'/'__init__.py').write_text('__version__ = "2.11.0-dev1"')
            (root/'app.py').write_text('# test'); (root/'requirements.txt').write_text('')
            class Locked:
                name=owned
                def cleanup(self): pass
            with patch.object(odk.tempfile,'TemporaryDirectory',return_value=Locked()), patch.object(odk,'execute',return_value=('ECHEC',1,'',.1)):
                report=odk.run(root,'confidentialite')
            self.assertTrue(report['finished']); self.assertEqual(report['status'],'ECHEC'); self.assertTrue(report['temp_cleanup_incomplete'])

    def test_cancelled_run_not_masked_by_cleanup_warning(self):
        result={}
        with tempfile.TemporaryDirectory() as owned:
            class Locked:
                name=owned
                def cleanup(self): pass
            with patch.object(odk.tempfile,'TemporaryDirectory',return_value=Locked()):
                with self.assertRaisesRegex(RuntimeError,'original'):
                    with odk.diagnostic_workspace(result): raise RuntimeError('original')
            self.assertTrue(result['temp_cleanup_incomplete'])
