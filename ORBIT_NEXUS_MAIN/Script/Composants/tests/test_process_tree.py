import unittest
from unittest.mock import Mock
from orbit.collectors import process_tree as t, details
from orbit.core.privacy import Rules


def row(pid,name='app.exe',age=20,parent=None):
    return details.Process(name,pid,10,'unknown',age_seconds=age,parent_pid=parent)


class ProcessTreeTests(unittest.TestCase):
    def test_snapshot_and_handle_close(self):
        k=Mock(); k.CreateToolhelp32Snapshot.return_value=123
        def fill(_h,ptr):
            e=ptr._obj; e.th32ProcessID=20; e.th32ParentProcessID=10; e.szExeFile='child.exe'; return True
        k.Process32FirstW.side_effect=fill; k.Process32NextW.return_value=False
        self.assertEqual(t.snapshot(kernel=k,last_error=lambda:18),{20:('child.exe',10)})
        k.CloseHandle.assert_called_once_with(123)
    def test_partial_and_failure_are_unknown(self):
        k=Mock(); k.CreateToolhelp32Snapshot.return_value=123
        k.Process32FirstW.return_value=True; k.Process32NextW.return_value=True
        self.assertEqual(t.snapshot(kernel=k,limit=1),{}); k.CloseHandle.assert_called_once_with(123)
        k.CloseHandle.reset_mock(); k.CreateToolhelp32Snapshot.return_value=-1
        self.assertEqual(t.snapshot(kernel=k),{}); k.CloseHandle.assert_not_called()
    def test_visible_parent_with_age_check(self):
        rows=[row(20,'child.exe',5),row(10,'parent.exe',30)]
        ids={20:('child.exe',10),10:('parent.exe',1)}
        self.assertEqual([r.parent_pid for r in t.attach(rows,ids,Rules())],[10,None])
        self.assertEqual([r.parent_pid for r in t.attach(rows,ids,Rules.parse('app:parent.exe'))],[None,None])
        self.assertEqual([r.parent_pid for r in t.attach(rows,ids,Rules.parse(r'dossier:C:\Secret'))],[None,None])
        self.assertEqual(t.attach([row(20,'child.exe',50),rows[1]],ids,Rules())[0].parent_pid,None)
        self.assertEqual(t.attach(rows,{**ids,10:('recycled.exe',1)},Rules())[0].parent_pid,None)
    def test_order_filter_cycle_and_depth(self):
        rows=[row(3,parent=2),row(2,parent=1),row(1)]
        self.assertEqual([(r.pid,p) for r,p in t.ordered_forest(rows)],[(1,None),(2,1),(3,2)])
        self.assertEqual([(r.pid,p) for r,p in t.ordered_forest(rows[:1])],[(3,None)])
        cycle=[row(1,parent=2),row(2,parent=1)]; result=t.ordered_forest(cycle)
        self.assertEqual(len(result),2); self.assertIsNone(result[0][1])
        result=t.ordered_forest(rows,max_depth=1); self.assertIsNone(result[-1][1])
