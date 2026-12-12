import tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from scripts import benchmark_packaging as p

class PackagingBenchmarkTests(unittest.TestCase):
    def test_command_modes_and_dist_paths(self):
        root=Path('source'); work=Path('work')
        for mode in ('onefile','onedir'):
            args=p.command('python',root,work,mode,work/'dist-cold')
            self.assertIn('--'+mode,args); self.assertNotIn('--clean',args)
            self.assertEqual(args[args.index('--distpath')+1],work/'dist-cold')
        with self.assertRaises(ValueError): p.command('python',root,work,'invalid',work)
    def test_comparison_never_mutates_sources_or_exe(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); (root/'app.py').write_text('pass'); (root/'orbit').mkdir(); (root/'orbit'/'__init__.py').write_text('pass'); (root/'ORBIT.exe').write_bytes(b'old')
            def trial(python,clone,workspace,mode,phase,log):
                self.assertNotEqual(root,clone)
                self.assertEqual('# RD:' in (clone/'app.py').read_text(),phase=='source_change')
                return {'mode':mode,'phase':phase,'status':'OK'}
            with patch.object(p.setup_cache,'inventory',return_value={}),patch.object(p.setup_cache,'pins',return_value={}),patch.object(p.setup_cache,'matches',return_value=True),patch.object(p,'trial',side_effect=trial):
                data=p.benchmark(root,'python',root/'result.json')
            self.assertEqual(len(data['trials']),6); self.assertEqual((root/'app.py').read_text(),'pass'); self.assertEqual((root/'ORBIT.exe').read_bytes(),b'old')
    def test_no_environment_no_trial(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(p.setup_cache,'inventory',return_value=None),patch.object(p.setup_cache,'pins',return_value={}),patch.object(p,'trial') as trial:
            with self.assertRaises(RuntimeError): p.benchmark(Path(tmp),'python',Path(tmp)/'out.json')
            trial.assert_not_called()
