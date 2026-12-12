"""Simulated native contracts: resource ownership, failure paths and fresh reads.
These are not a replacement for the real Windows ODK probe.
"""
import ctypes
import sys
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from orbit.core import session_guard, com_lane
from orbit.collectors import live


class DesktopContractTests(unittest.TestCase):
    def setUp(self):
        session_guard._libraries.cache_clear()
        self.addCleanup(session_guard._libraries.cache_clear)
        self.wts=Mock(); self.user=Mock()
        self.state=ctypes.c_int(0)
        self.size=ctypes.sizeof(ctypes.c_int)
        self.query_ok=True; self.pointer=True; self.desktop='Default'; self.info_ok=True
        def query(_,session,kind,data,size):
            self.assertEqual((session,kind),(0xffffffff,8))
            data._obj.value=ctypes.addressof(self.state) if self.pointer else None
            size._obj.value=self.size
            return self.query_ok
        def info(handle,kind,buf,size,required):
            self.assertEqual((handle,kind),(17,2))
            ctypes.cast(buf,ctypes.POINTER(ctypes.c_wchar*256)).contents.value=self.desktop
            return self.info_ok
        self.wts.WTSQuerySessionInformationW.side_effect=query
        self.user.OpenInputDesktop.return_value=17
        self.user.GetUserObjectInformationW.side_effect=info
        self.loader=Mock(side_effect=lambda name,**kw: {'wtsapi32':self.wts,'user32':self.user}[name])
        for p in (patch.object(session_guard,'os',SimpleNamespace(name='nt')),patch.object(ctypes,'WinDLL',self.loader,create=True)):
            p.start(); self.addCleanup(p.stop)

    def test_active_then_locked_then_active_reuses_libraries_not_state(self):
        self.assertTrue(session_guard.desktop_observable())
        self.desktop='Winlogon'; self.assertFalse(session_guard.desktop_observable())
        self.desktop='Default'; self.assertTrue(session_guard.desktop_observable())
        self.assertEqual(self.loader.call_count,2)
        self.assertEqual(self.wts.WTSFreeMemory.call_count,3)
        self.assertEqual(self.user.CloseDesktop.call_count,3)
        self.user.OpenInputDesktop.assert_called_with(0,False,0x0001)

    def test_disconnected_session_never_opens_desktop(self):
        self.state.value=4
        self.assertFalse(session_guard.desktop_observable())
        self.wts.WTSFreeMemory.assert_called_once(); self.user.OpenInputDesktop.assert_not_called()

    def test_invalid_wts_size_frees_memory(self):
        self.size=0; self.assertFalse(session_guard.desktop_observable())
        self.wts.WTSFreeMemory.assert_called_once(); self.user.OpenInputDesktop.assert_not_called()

    def test_failed_query_frees_returned_pointer(self):
        self.query_ok=False; self.assertFalse(session_guard.desktop_observable())
        self.wts.WTSFreeMemory.assert_called_once()

    def test_null_pointer_never_freed_or_observed(self):
        self.pointer=False; self.assertFalse(session_guard.desktop_observable())
        self.wts.WTSFreeMemory.assert_not_called(); self.user.OpenInputDesktop.assert_not_called()

    def test_missing_desktop_handle_is_unknown(self):
        self.user.OpenInputDesktop.return_value=0
        self.assertFalse(session_guard.desktop_observable()); self.user.CloseDesktop.assert_not_called()

    def test_failed_desktop_info_closes_handle(self):
        self.info_ok=False; self.assertFalse(session_guard.desktop_observable()); self.user.CloseDesktop.assert_called_once_with(17)

    def test_native_error_fails_closed_and_closes_handle(self):
        self.user.GetUserObjectInformationW.side_effect=OSError('synthetic')
        self.assertFalse(session_guard.desktop_observable()); self.user.CloseDesktop.assert_called_once_with(17)

    def test_loader_failure_not_cached_as_observable(self):
        self.loader.side_effect=OSError('synthetic')
        self.assertFalse(session_guard.desktop_observable()); self.assertFalse(session_guard.desktop_observable())
        self.assertEqual(self.loader.call_count,2)


class ProcessContractTests(unittest.TestCase):
    def test_process_identity_reuses_dll_and_closes_handle_every_time(self):
        live._kernel_library.cache_clear(); self.addCleanup(live._kernel_library.cache_clear)
        kernel=Mock(); kernel.OpenProcess.return_value=12
        loader=Mock(return_value=kernel)
        with patch.object(ctypes,'WinDLL',loader,create=True),patch.object(live,'_creation_token',side_effect=[11,22,None]):
            self.assertEqual(live.process_creation(4),11); self.assertEqual(live.process_creation(4),22); self.assertIsNone(live.process_creation(4))
            kernel.OpenProcess.return_value=0; self.assertIsNone(live.process_creation(4))
        self.assertEqual(loader.call_count,1); self.assertEqual(kernel.CloseHandle.call_count,3)

    def test_process_handle_closed_on_identity_failure(self):
        live._kernel_library.cache_clear(); self.addCleanup(live._kernel_library.cache_clear)
        kernel=Mock(); kernel.OpenProcess.return_value=12
        with patch.object(ctypes,'WinDLL',Mock(return_value=kernel),create=True),patch.object(live,'_creation_token',side_effect=OSError('synthetic')):
            with self.assertRaises(OSError): live.process_creation(4)
        kernel.CloseHandle.assert_called_once_with(12)


class ComContractTests(unittest.TestCase):
    def test_apartment_balanced_on_success_and_failure(self):
        fake=SimpleNamespace(CoInitialize=Mock(),CoUninitialize=Mock())
        with patch.dict(sys.modules,{'pythoncom':fake}):
            self.assertEqual(com_lane.in_apartment(lambda:'ok'),'ok')
            with self.assertRaises(OSError): com_lane.in_apartment(Mock(side_effect=OSError('synthetic')))
        self.assertEqual(fake.CoInitialize.call_count,2); self.assertEqual(fake.CoUninitialize.call_count,2)

    def test_apartment_not_uninitialized_if_initialization_fails(self):
        fake=SimpleNamespace(CoInitialize=Mock(side_effect=OSError('synthetic')),CoUninitialize=Mock())
        with patch.dict(sys.modules,{'pythoncom':fake}):
            with self.assertRaises(OSError): com_lane.in_apartment(Mock())
        fake.CoUninitialize.assert_not_called()

    def test_shortcut_and_folder_only_return_text(self):
        broken=Mock(); broken.HWND='invalid'
        other=SimpleNamespace(HWND=1)
        target=SimpleNamespace(HWND=2,Document=SimpleNamespace(Folder=SimpleNamespace(Self=SimpleNamespace(Path='C:\\Synthetic'))))
        shell=Mock(); shell.Windows.return_value=[broken,other,target]
        shell.CreateShortcut.return_value=SimpleNamespace(TargetPath='C:\\Synthetic.txt')
        client=SimpleNamespace(Dispatch=Mock(return_value=shell))
        win32=SimpleNamespace(client=client)
        fake=SimpleNamespace(CoInitialize=Mock(),CoUninitialize=Mock())
        with patch.dict(sys.modules,{'pythoncom':fake,'win32com':win32,'win32com.client':client}):
            self.assertEqual(com_lane.resolve_shortcut('fixture.lnk',timeout=1).value,'C:\\Synthetic.txt')
            self.assertEqual(com_lane.resolve_folder(2,timeout=1).value,'C:\\Synthetic')
            self.assertEqual(com_lane.resolve_folder(999,timeout=1).value,'')
        self.assertEqual(fake.CoInitialize.call_count,3); self.assertEqual(fake.CoUninitialize.call_count,3)

    def test_thread_start_failure_releases_lane(self):
        lane=com_lane.ReadLane()
        with patch.object(com_lane,'Thread',return_value=SimpleNamespace(start=Mock(side_effect=RuntimeError('synthetic')))):
            self.assertEqual(lane.read(lambda:'bad',1).state,'error')
        self.assertEqual(lane.read(lambda:'ok',1).value,'ok')
