"""BIS.6 regression contracts; Windows APIs mocked, not visual proof."""
import contextlib, io, shutil, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from tests import qt_stubs
from tests.test_setup_auto import fixture, deployment
from scripts import setup_cache as cache, setup_modular as modular, setup_auto as auto
from scripts.rd_modulaire import payload
from orbit.ui import liquid_glass as glass, theme
ROOT=Path(__file__).resolve().parents[1]
LEGACY='5cee2b0cf38f63feb0917e3c46425e06aba0bd05f37086461750d21ad169ed96'

class SlimSetup(unittest.TestCase):
    def test_slim_pins(self):
        pins=cache.runtime_pins(cache.pins(ROOT))
        self.assertNotIn('pyside6',pins); self.assertNotIn('pyside6-addons',pins)
        self.assertEqual(pins['pyside6-essentials'],pins['shiboken6'])
        self.assertIn('coverage',pins); self.assertIn('psutil',pins)
    def test_slim_install(self):
        pins=cache.runtime_pins(cache.pins(ROOT)); stage=Mock()
        with patch.object(cache,'inventory',side_effect=[None,{'packages':pins}]),contextlib.redirect_stdout(io.StringIO()):
            cache.dependencies('python',ROOT,io.StringIO(),stage,slim=True)
        args=stage.call_args_list[0].args[1]
        self.assertIn('--no-compile',args); self.assertIn('pyside6-essentials=='+pins['pyside6-essentials'],args)
        self.assertNotIn('pyside6=='+pins['pyside6-essentials'],args)
        self.assertEqual(stage.call_args_list[-1].args[1][-1],'check')
    def fixture_legacy(self,root):
        fixture(root)
        for name in ('bootstrap.py','payload.py','runtime_legacy.spec'):
            shutil.copyfile(ROOT/'scripts/rd_modulaire'/name,root/'scripts/rd_modulaire'/name)
        shutil.copyfile(ROOT/'scripts/rd_modulaire/runtime_legacy.spec',root/'scripts/rd_modulaire/runtime.spec')
        shutil.copyfile(ROOT/'orbit/assets/orbit.ico',root/'orbit/assets/orbit.ico')
    def test_recipe_compat(self):
        self.assertEqual(modular.recipe_id(ROOT,legacy=True),LEGACY)
        self.assertNotEqual(modular.recipe_id(ROOT),LEGACY)
    def test_existing_runtime(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'ORBIT_v5.old';self.fixture_legacy(root);before=deployment(root,install_only=True)
            shutil.copyfile(ROOT/'scripts/rd_modulaire/runtime.spec',root/'scripts/rd_modulaire/runtime.spec')
            (root/'app.py').write_text('import math\nvalue=2\n')
            self.assertEqual(modular.identity(root)['recipe_sha256'],LEGACY)
            self.assertEqual(auto.choose(root,install_only=True),'modular_update')
            after=deployment(root,install_only=True)
            self.assertTrue(after['runtime_reused']);self.assertEqual(after['tests_executed'],0)
            self.assertEqual(after['runtime_sha256'],before['runtime_sha256']);self.assertNotEqual(after['payload_id'],before['payload_id'])
    def test_sibling_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            old=Path(tmp)/'ORBIT_v5.old';new=Path(tmp)/'ORBIT_v5.new';self.fixture_legacy(old);self.fixture_legacy(new)
            first=deployment(old,install_only=True)
            shutil.copyfile(ROOT/'scripts/rd_modulaire/runtime.spec',new/'scripts/rd_modulaire/runtime.spec')
            (new/'app.py').write_text('import math\nvalue=2\n')
            seed=auto.find_local_donor(new);self.assertEqual(seed,old/modular.RUNTIME)
            self.assertEqual(auto.choose(new,seed=seed,install_only=True),'modular_seed')
            data=deployment(new,seed=seed,install_only=True)
            self.assertTrue(data['runtime_imported']);self.assertEqual(data['tests_executed'],0)
            self.assertEqual(data['runtime_sha256'],first['runtime_sha256'])
            self.assertEqual(len(list((new/modular.RUNTIME/payload.PAYLOADS).iterdir())),1)
    def test_corrupted_donor(self):
        with tempfile.TemporaryDirectory() as tmp:
            old=Path(tmp)/'ORBIT_v5.old';new=Path(tmp)/'ORBIT_v5.new';self.fixture_legacy(old);self.fixture_legacy(new)
            deployment(old,install_only=True);(old/modular.RUNTIME/'_internal/python.dll').write_bytes(b'changed')
            self.assertIsNone(auto.find_local_donor(new))
class BlurMode(unittest.TestCase):
    def test_blur_request(self):
        window=SimpleNamespace(winId=lambda:17)
        with patch.object(glass,'supported',return_value=True),patch.object(glass,'request',return_value=True) as request,patch.object(glass,'sync_native_rounding',return_value=True),patch.object(glass,'sync_rounding',return_value='smooth'):
            for density in (45,80):
                self.assertEqual(glass.apply_window_appearance(window,None,theme.Glass(True,strength=density,renderer='blur'),prepared=True,shown=True),'requested')
            request.assert_called_once_with(17,4,theme.Glass().tint)
    def test_blur_refused(self):
        window=SimpleNamespace(winId=lambda:17)
        with patch.object(glass,'supported',return_value=True),patch.object(glass,'request',return_value=False) as request,patch.object(glass,'sync_rounding',return_value='smooth'):
            self.assertEqual(glass.apply_window_appearance(window,None,theme.Glass(True,renderer='blur'),prepared=True,shown=True),'smooth_fallback')
            self.assertEqual([x.args[1] for x in request.call_args_list],[4,3])
    def test_region_failure(self):
        window=SimpleNamespace(winId=lambda:17)
        with patch.object(glass,'supported',return_value=True),patch.object(glass,'request',return_value=True) as request,patch.object(glass,'sync_native_rounding',side_effect=[False,True]),patch.object(glass,'sync_rounding',return_value='smooth'):
            self.assertEqual(glass.apply_window_appearance(window,None,theme.Glass(True,renderer='blur'),prepared=True,shown=True),'smooth_fallback')
            self.assertEqual([x.args[1] for x in request.call_args_list],[4,0]);self.assertIsNone(window._liquid_request_key)
    def test_region_resize(self):
        window=SimpleNamespace(winId=lambda:17,width=lambda:1000,height=lambda:600,devicePixelRatioF=lambda:1.25,isMaximized=lambda:False,isFullScreen=lambda:False)
        with patch.object(glass,'native_region',return_value=True) as region:
            self.assertTrue(glass.sync_native_rounding(window,enabled=True));self.assertTrue(glass.sync_native_rounding(window,enabled=True))
            region.assert_called_once_with(17,1250,750,70)
            window.isMaximized=lambda:True;self.assertTrue(glass.sync_native_rounding(window,enabled=True));region.assert_called_with(17,0,0,0)
    def test_switch_to_transparent(self):
        window=SimpleNamespace(winId=lambda:17,_liquid_request_key=(17,4,theme.Glass().tint))
        with patch.object(glass,'supported',return_value=True),patch.object(glass,'request',return_value=True) as request,patch.object(glass,'sync_native_rounding',return_value=True) as region,patch.object(glass,'sync_rounding',return_value='smooth'):
            self.assertEqual(glass.apply_window_appearance(window,None,theme.Glass(True),prepared=True,shown=True),'smooth')
            request.assert_called_once_with(17,0,theme.Glass().tint);region.assert_called_once_with(window,enabled=False)
