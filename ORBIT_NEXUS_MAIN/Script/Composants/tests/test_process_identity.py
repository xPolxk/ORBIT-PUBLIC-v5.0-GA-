import ctypes
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from orbit.collectors import live
from orbit.core.usage import Usage


class ProcessIdentityTests(unittest.TestCase):
    def test_native_filetime_token(self):
        kernel=Mock()
        def times(_handle,created,*_):
            created._obj.dwLowDateTime=23; created._obj.dwHighDateTime=1; return True
        kernel.GetProcessTimes.side_effect=times
        self.assertEqual(live._creation_token(kernel,1),(1<<32)+23)
    def test_missing_handle_token_is_unknown(self):
        kernel=Mock(); kernel.GetProcessTimes.return_value=False
        self.assertIsNone(live._creation_token(kernel,1))
    def test_pid_reuse_does_not_count_duration(self):
        usage=Usage(); old=live.Observation(1,2,'a.exe',created=100); new=live.Observation(1,2,'a.exe',created=200)
        for obs,t in ((old,1),(old,2),(new,3),(new,4)): usage.sample(obs,t,1700000000+t)
        self.assertEqual(usage.ranked(),[('a.exe',2)])
    def test_same_process_different_window_still_counts(self):
        usage=Usage(); usage.sample(live.Observation(1,2,'a.exe',created=100),1,1); usage.sample(live.Observation(3,2,'a.exe',created=100),2,2)
        self.assertEqual(usage.ranked(),[('a.exe',1)])
    def test_reused_pid_disappearance(self):
        gui=SimpleNamespace(IsWindow=lambda _:True); proc=SimpleNamespace(GetWindowThreadProcessId=lambda _:(1,2))
        o=live.Observation(1,2,'a.exe',created=100)
        with patch.object(live,'os',SimpleNamespace(name='nt')),patch.dict(sys.modules,{'win32gui':gui,'win32process':proc}):
            for token,expected in ((100,True),(200,False),(None,None)):
                with patch.object(live,'process_creation',return_value=token): self.assertIs(live.window_present(o),expected)
