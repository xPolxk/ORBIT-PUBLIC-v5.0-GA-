import unittest
from unittest.mock import Mock
from orbit.collectors import process_metrics as m, details
from orbit.core.privacy import Rules


def kernel(path=r'C:\Program Files\app.exe'):
    k=Mock(); k.OpenProcess.return_value=99
    def image(_h,_flags,buf,size): buf.value=path; return True
    def times(_h,created,exited,kernel_time,user_time):
        created._obj.dwLowDateTime=123
        kernel_time._obj.dwLowDateTime=20_000_000; user_time._obj.dwLowDateTime=10_000_000
        return True
    def io(_h,ptr): ptr._obj.ReadTransferCount=1048576; ptr._obj.WriteTransferCount=2097152; return True
    k.QueryFullProcessImageNameW.side_effect=image; k.GetProcessTimes.side_effect=times; k.GetProcessIoCounters.side_effect=io
    return k


class MetricsTests(unittest.TestCase):
    def test_native_counters_limited_handle_and_close(self):
        k=kernel(); v=m.read(100,'app.exe',Rules(),kernel=k)
        self.assertEqual(v,m.Counters(3.,1048576,2097152)); k.OpenProcess.assert_called_once_with(0x1000,False,100); k.CloseHandle.assert_called_once_with(99)

    def test_pid_reuse_different_name_and_excluded_path(self):
        for path,rules in [(r'C:\x\different.exe',Rules()),(r'C:\secret\app.exe',Rules.parse(r'dossier:C:\secret'))]:
            k=kernel(path); self.assertIsNone(m.read(100,'app.exe',rules,kernel=k)); k.GetProcessTimes.assert_not_called(); k.GetProcessIoCounters.assert_not_called(); k.CloseHandle.assert_called_once()

    def test_refused_handle_not_zero_metric(self):
        k=kernel(); k.OpenProcess.return_value=0
        self.assertIsNone(m.read(100,'app.exe',Rules(),kernel=k)); k.CloseHandle.assert_not_called()

    def test_partial_counter_unknown_not_zero(self):
        k=kernel(); k.GetProcessIoCounters.side_effect=None; k.GetProcessIoCounters.return_value=False
        self.assertEqual(m.read(100,'app.exe',Rules(),kernel=k),m.Counters(3.,None,None))
        k=kernel(); k.GetProcessTimes.side_effect=None; k.GetProcessTimes.return_value=False
        self.assertEqual(m.read(100,'app.exe',Rules(),kernel=k),m.Counters(None,1048576,2097152))

    def test_excluded_name_no_native_read(self):
        k=kernel(); self.assertIsNone(m.read(100,'app.exe',Rules.parse('app:app.exe'),kernel=k)); k.OpenProcess.assert_not_called()

    def test_count_budget_preserves_all_rows(self):
        rows=[details.Process('app.exe',i,10,'unknown') for i in range(1,5)]
        fn=Mock(return_value=m.Counters(3,10,20)); result=details.enrich_processes(rows,Rules(),probe=fn,limit=2,clock=lambda:0)
        self.assertEqual(fn.call_count,2); self.assertEqual([r.cpu_seconds for r in result],[3,3,None,None]); self.assertEqual(len(result),4)

    def test_time_budget_no_late_probe(self):
        rows=[details.Process('app.exe',i,10,'unknown') for i in range(1,4)]; clock=iter((0,.1,.6,.7))
        fn=Mock(return_value=m.Counters(1,2,3)); result=details.enrich_processes(rows,Rules(),probe=fn,budget=.5,clock=lambda:next(clock))
        self.assertEqual(fn.call_count,1); self.assertEqual([r.cpu_seconds for r in result],[1,None,None])
