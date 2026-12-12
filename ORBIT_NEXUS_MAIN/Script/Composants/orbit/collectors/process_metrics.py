"""Optional instantaneous read-only cumulative process counters (Windows).

No command lines, usernames, handles retained, CPU %, or lifetime inference.
Query name and counters on the same limited-information process handle.
"""
from dataclasses import dataclass
import ctypes
from ctypes import wintypes
import ntpath
import sys
import time


@dataclass(frozen=True)
class Counters:
    cpu_seconds: float | None = None
    read_bytes: int | None = None
    write_bytes: int | None = None
    age_seconds: float | None = None


class IoCounters(ctypes.Structure):
    _fields_=[(name,ctypes.c_uint64) for name in ('ReadOperationCount','WriteOperationCount','OtherOperationCount',
        'ReadTransferCount','WriteTransferCount','OtherTransferCount')]


def _ticks(ft):
    return (ft.dwHighDateTime<<32)|ft.dwLowDateTime


def read(pid, expected_name, rules, *, kernel=None, now=None):
    if type(pid) is not int or not 0<pid<=0xffffffff or not expected_name: return None
    if rules.excludes('',expected_name) and not rules.folders: return None
    if kernel is None:
        if sys.platform!='win32': return None
        try: kernel=ctypes.WinDLL('kernel32',use_last_error=True)
        except (AttributeError,OSError): return None
    try:
        kernel.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
        kernel.OpenProcess.restype=wintypes.HANDLE
        kernel.CloseHandle.argtypes=[wintypes.HANDLE]; kernel.CloseHandle.restype=wintypes.BOOL
        kernel.QueryFullProcessImageNameW.argtypes=[wintypes.HANDLE,wintypes.DWORD,wintypes.LPWSTR,ctypes.POINTER(wintypes.DWORD)]
        kernel.QueryFullProcessImageNameW.restype=wintypes.BOOL
        kernel.GetProcessTimes.argtypes=[wintypes.HANDLE,*(ctypes.POINTER(wintypes.FILETIME) for _ in range(4))]
        kernel.GetProcessTimes.restype=wintypes.BOOL
        kernel.GetProcessIoCounters.argtypes=[wintypes.HANDLE,ctypes.POINTER(IoCounters)]
        kernel.GetProcessIoCounters.restype=wintypes.BOOL
        handle=kernel.OpenProcess(0x1000,False,pid)
        if not handle: return None
        try:
            buf=ctypes.create_unicode_buffer(32768); size=wintypes.DWORD(len(buf))
            if not kernel.QueryFullProcessImageNameW(handle,0,buf,ctypes.byref(size)): return None
            path=buf.value
            # PID can be recycled between tasklist and opening a handle. A
            # different image is rejected. Same-name PID reuse is not proof
            # of identical lifetime; these are fresh cumulative counters.
            if ntpath.basename(path).casefold()!=expected_name.casefold() or rules.excludes(path,expected_name): return None
            ft=wintypes.FILETIME; created,exited,kernel_time,user_time=(ft() for _ in range(4))
            cpu=None; rb=wb=None; age=None
            if kernel.GetProcessTimes(handle,ctypes.byref(created),ctypes.byref(exited),ctypes.byref(kernel_time),ctypes.byref(user_time)) and _ticks(created):
                cpu=(_ticks(kernel_time)+_ticks(user_time))/10_000_000
                start=_ticks(created)/10_000_000-11644473600
                current=time.time() if now is None else now
                if 0<start<=current: age=current-start
            counters=IoCounters()
            if kernel.GetProcessIoCounters(handle,ctypes.byref(counters)):
                rb,wb=counters.ReadTransferCount,counters.WriteTransferCount
            return Counters(cpu,rb,wb,age) if cpu is not None or rb is not None else None
        finally: kernel.CloseHandle(handle)
    except (AttributeError,OSError,ValueError,TypeError):
        return None
