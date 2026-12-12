import json,tempfile,unittest
from pathlib import Path
from unittest.mock import Mock
from scripts.rd_modulaire import payload as p

class ModularPayloadRDTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup); self.base=Path(temp.name)
        self.source=self.base/'source'; self.source.mkdir(); self.portable=self.base/'runtime'; self.portable.mkdir()
        (self.source/'app.py').write_text('import math\nvalue=1\n'); (self.source/'requirements.txt').write_text('')
        (self.source/'orbit').mkdir(); (self.source/'orbit'/'__init__.py').write_text('')
        self.signature=p.manifest_for(p.read_files(self.source,source=True))['dependency_contract']
        (self.portable/p.RUNTIME).write_bytes(p.canonical({'format':1,'dependency_contract':self.signature}))
    def test_ui_change_reuses_contract_not_payload_id(self):
        first=p.update(self.source,self.portable,Mock()); (self.source/'app.py').write_text('import math\nvalue=2\n')
        second=p.update(self.source,self.portable,Mock()); self.assertNotEqual(first,second)
        self.assertEqual(p.resolve(self.portable).name,second); self.assertTrue(p.resolve(self.portable,first).is_dir())
    def test_import_or_dependency_change_refuses_runtime(self):
        first=p.update(self.source,self.portable,Mock()); (self.source/'app.py').write_text('import math, json\n')
        probe=Mock()
        with self.assertRaises(ValueError): p.update(self.source,self.portable,probe)
        probe.assert_not_called(); self.assertEqual(p.resolve(self.portable).name,first)
    def test_failed_probe_preserves_active_pointer(self):
        first=p.update(self.source,self.portable,Mock()); (self.source/'app.py').write_text('import math\nvalue=2\n')
        with self.assertRaises(RuntimeError): p.update(self.source,self.portable,Mock(side_effect=RuntimeError('fail')))
        self.assertEqual(p.resolve(self.portable).name,first)
    def test_tamper_and_unknown_file_rejected(self):
        p.update(self.source,self.portable,Mock()); root=p.resolve(self.portable)
        (root/'json.py').write_text('')
        with self.assertRaises(ValueError): p.resolve(self.portable)
        (root/'json.py').unlink(); (root/'app.py').write_text('import math\nvalue=5\n')
        with self.assertRaises(ValueError): p.resolve(self.portable)
    def test_pointer_path_escape_rejected(self):
        (self.portable/p.POINTER).write_text(json.dumps({'payload_id':'../outside'}))
        with self.assertRaises(ValueError): p.resolve(self.portable)
    def test_source_mutation_during_probe_preserves_pointer(self):
        first=p.update(self.source,self.portable,Mock()); (self.source/'app.py').write_text('import math\nvalue=2\n')
        def probe(*args): (self.source/'app.py').write_text('import math\nvalue=3\n')
        with self.assertRaises(ValueError): p.update(self.source,self.portable,probe)
        self.assertEqual(p.resolve(self.portable).name,first)
    def test_syntax_error_before_publication(self):
        (self.source/'app.py').write_text('if:')
        with self.assertRaises(SyntaxError): p.update(self.source,self.portable,Mock())
        self.assertFalse((self.portable/p.POINTER).exists())
    def test_unknown_payload_file_denied(self):
        (self.source/'orbit'/'surprise.exe').write_bytes(b'x')
        with self.assertRaises(ValueError): p.stage(self.source,self.portable)
