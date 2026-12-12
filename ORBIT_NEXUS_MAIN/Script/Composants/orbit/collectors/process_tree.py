"""Best-effort local Toolhelp parent relationships; no history, no command lines.
PID and executable name matching across snapshots is indicative, not identity.
"""
import ctypes
import sys
from dataclasses import replace

from ctypes import wintypes


class Entry(ctypes.Structure):
    _fields_ = [('dwSize', ctypes.c_uint32), ('cntUsage', ctypes.c_uint32),
                ('th32ProcessID', ctypes.c_uint32), ('th32DefaultHeapID', ctypes.c_size_t),
                ('th32ModuleID', ctypes.c_uint32), ('cntThreads', ctypes.c_uint32),
                ('th32ParentProcessID', ctypes.c_uint32), ('pcPriClassBase', ctypes.c_int32),
                ('dwFlags', ctypes.c_uint32), ('szExeFile', ctypes.c_wchar * 260)]


def snapshot(*, kernel=None, last_error=None, limit=8192):
    if type(limit) is not int or not 1 <= limit <= 8192:
        raise ValueError('Limite d’instantané invalide.')
    if kernel is None:
        if sys.platform != 'win32': return {}
        try: kernel=ctypes.WinDLL('kernel32',use_last_error=True)
        except (AttributeError,OSError): return {}
    if last_error is None: last_error=getattr(ctypes,'get_last_error',lambda:0)
    try:
        kernel.CreateToolhelp32Snapshot.argtypes=[wintypes.DWORD,wintypes.DWORD]
        kernel.CreateToolhelp32Snapshot.restype=wintypes.HANDLE
        kernel.CloseHandle.argtypes=[wintypes.HANDLE]; kernel.CloseHandle.restype=wintypes.BOOL
        for fn in (kernel.Process32FirstW,kernel.Process32NextW):
            fn.argtypes=[wintypes.HANDLE,ctypes.POINTER(Entry)]; fn.restype=wintypes.BOOL
        handle=kernel.CreateToolhelp32Snapshot(2,0)
        if handle in (None,0,-1,ctypes.c_void_p(-1).value): return {}
        try:
            entry=Entry(); entry.dwSize=ctypes.sizeof(entry)
            if not kernel.Process32FirstW(handle,ctypes.byref(entry)): return {}
            rows={}
            for i in range(limit):
                pid,ppid,name=entry.th32ProcessID,entry.th32ParentProcessID,entry.szExeFile
                if pid in rows: return {}  # ambiguous snapshot
                rows[pid]=(name,ppid)
                entry.dwSize=ctypes.sizeof(entry)
                if not kernel.Process32NextW(handle,ctypes.byref(entry)):
                    return rows if last_error()==18 else {}  # ERROR_NO_MORE_FILES
            return {}  # refuse partial hierarchy
        finally: kernel.CloseHandle(handle)
    except (AttributeError,OSError,ValueError,TypeError,ctypes.ArgumentError):
        return {}


def attach(rows, identities, rules):
    """Only link visible matching names with compatible observed process ages.
    No parent PID or name retained when unavailable, excluded or ambiguous.
    """
    if rules.folders: return rows
    by_pid={r.pid:r for r in rows}
    if len(by_pid)!=len(rows): return rows
    result=[]
    for r in rows:
        parent=None
        identity=identities.get(r.pid)
        if identity and identity[0].casefold()==r.name.casefold():
            p=by_pid.get(identity[1]); pi=identities.get(identity[1])
            if (p and p.pid!=r.pid and p.pid>0 and pi and pi[0].casefold()==p.name.casefold()
                    and not rules.excludes('',p.name) and not rules.excludes('',r.name)
                    and r.age_seconds is not None and p.age_seconds is not None
                    and p.age_seconds>r.age_seconds+1):
                parent=p.pid
        result.append(replace(r,parent_pid=parent))
    return result


def ordered_forest(rows, *, max_depth=32):
    """Parent-before-child order, safe for filtered rows, cycles and deep trees.
    Return (row, effective parent PID or None), never drop a row.
    """
    by_pid={r.pid:r for r in rows}; emitted=set(); visiting=set(); out=[]; depths={}
    if len(by_pid)!=len(rows): return [(r,None) for r in rows]
    for r in rows:
        chain=[]; current=r
        while current.pid not in emitted and current.pid not in visiting:
            visiting.add(current.pid); chain.append(current)
            p=by_pid.get(current.parent_pid)
            if p is None: break
            current=p
        for node in reversed(chain):
            p=node.parent_pid
            if p not in emitted or depths[p]>=max_depth: p=None
            depths[node.pid]=0 if p is None else depths[p]+1
            out.append((node,p)); emitted.add(node.pid); visiting.discard(node.pid)
    return out
