"""Optional terminal-only dashboard. Never participates in build qualification."""
from collections import deque
import os
import shutil
import sys

ESC = '\x1b['


def frame(columns, rows, elapsed, complete, total, logs):
    """Render without scrolling or overwriting logs, including after resize."""
    columns, rows = max(1, columns), max(1, rows)
    width = max(0, columns-1)  # Avoid the terminal's automatic wrap column.
    clock = f'{elapsed//60:02d}:{elapsed%60:02d}'
    steps = f'{complete:02d}/{total:02d}'
    if width < max(len(clock),len(steps)) or rows < 3:
        return [f'{clock} {steps}'[:width]][:rows]
    lines = [clock.rjust(width),steps.rjust(width)]
    lines += [line[:width] for line in list(logs)[-(rows-2):]]
    return lines


def enable_vt(stream):
    """Return a restoration callback, or None if cursor control is unavailable."""
    if not stream.isatty(): return None
    if os.name != 'nt':
        return (lambda: None) if os.environ.get('TERM','dumb') != 'dumb' else None
    import ctypes as c
    from ctypes import wintypes as w
    import msvcrt
    kernel = c.WinDLL('kernel32', use_last_error=True)
    get = kernel.GetConsoleMode; get.argtypes = [w.HANDLE,c.POINTER(w.DWORD)]; get.restype = w.BOOL
    set_mode = kernel.SetConsoleMode; set_mode.argtypes = [w.HANDLE,w.DWORD]; set_mode.restype = w.BOOL
    handle = msvcrt.get_osfhandle(stream.fileno()); old=w.DWORD()
    if not get(handle,c.byref(old)) or not set_mode(handle,old.value|0x0001|0x0004): return None
    return lambda: set_mode(handle,old.value)


class SetupDisplay:
    def __init__(self, stream=None, *, size=shutil.get_terminal_size, enable=enable_vt):
        self.stream = sys.stdout if stream is None else stream
        self.size=size; self.enable=enable; self.restore=None
        self.logs=deque(maxlen=8192); self.last=None; self.active=False

    def _write(self, value):
        self.stream.write(value); self.stream.flush()

    def open(self):
        try:
            self.restore=self.enable(self.stream)
            if self.restore is None: return False
            self.active=True
            self._write(ESC+'?1049h'+ESC+'?25l'+ESC+'2J')
            return True
        except (OSError,ValueError,TypeError,AttributeError,RuntimeError):
            self.close(); return False

    def tick(self, elapsed, complete, total, line=None):
        if line is not None: self.logs.append(line)
        if not self.active: return False
        try:
            cols,rows=self.size()
            key=(cols,rows,elapsed,complete,total,len(self.logs),self.logs[-1] if self.logs else None)
            if key!=self.last:
                lines=frame(cols,rows,elapsed,complete,total,self.logs)
                self._write(ESC+'H'+''.join(f'{ESC}{i+1};1H{ESC}2K{line}' for i,line in enumerate(lines))+ESC+'J')
                self.last=key
            return True
        except (OSError,ValueError,TypeError,AttributeError,RuntimeError):
            self.close(); return False

    def close(self):
        active=self.active; self.active=False
        try:
            if active: self._write(ESC+'?25h'+ESC+'?1049l')
        except (OSError,ValueError,TypeError,AttributeError,RuntimeError): pass
        finally:
            restore,self.restore=self.restore,None
            if restore is not None:
                try: restore()
                except (OSError,ValueError,TypeError,AttributeError,RuntimeError): pass
        if active:
            # Keep the ordinary console transcript after leaving the fixed view.
            try:
                for line in self.logs: self._write(line+'\n')
            except (OSError,ValueError,TypeError,AttributeError,RuntimeError): pass
        self.logs.clear()
