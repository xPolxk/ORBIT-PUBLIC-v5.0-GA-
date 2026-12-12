"""Subprocess ownership, isolation and cancellation."""
import contextlib, os, signal, subprocess, tempfile, time
from .report import normalize_output
from .resources import start_monitor

MAX_OUTPUT = 64 * 1024 * 1024

@contextlib.contextmanager
def exclusive(root):
    # OS-level lock releases on exit/crash. Never remove the lock file while locked.
    with (root/'.odk.lock').open('a+b') as f:
        if f.tell()==0: f.write(b'0'); f.flush()
        f.seek(0)
        if os.name=='nt':
            import msvcrt
            msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
            try: yield
            finally: f.seek(0); msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)
        else:
            import fcntl
            fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
            try: yield
            finally: fcntl.flock(f,fcntl.LOCK_UN)


def stop_child(proc):
    # Only the subprocess tree started by ODK, never an existing ORBIT instance.
    if proc.poll() is not None: return
    if os.name=='nt':
        try:
            subprocess.run(['taskkill','/PID',str(proc.pid),'/T','/F'],stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL,timeout=10,creationflags=subprocess.CREATE_NO_WINDOW)
        except (OSError,subprocess.TimeoutExpired): pass
    else:
        try: os.killpg(proc.pid,signal.SIGKILL)
        except ProcessLookupError: pass
    if proc.poll() is None: proc.kill()
    proc.wait(timeout=10)


class LiveLines:
    """Independent read handle; never seek the child's stdout write handle."""
    def __init__(self, stream, callback):
        self.stream=stream; self.callback=callback; self.pending=b''

    def poll(self, final=False):
        # Bounded reads, so heavy output cannot starve the timeout/cancellation checks.
        for _ in range(1024 if final else 16):
            chunk=self.stream.read(65536)
            if not chunk: break
            lines=(self.pending+chunk).split(b'\n')
            self.pending=lines.pop()
            for raw in lines: self.emit(raw)
            if len(self.pending)>1024*1024:
                self.emit(self.pending); self.pending=b''
        if final and self.pending:
            self.emit(self.pending); self.pending=b''

    def emit(self, raw):
        for line in normalize_output(raw.decode('utf-8',errors='replace').rstrip('\r')).split('\n'):
            try: self.callback(line)
            except (OSError,ValueError,UnicodeError): pass


def execute(args, root, env, timeout, cancel, *, defer_cancel=False, metrics_out=None, progress=None, on_line=None):
    start=time.monotonic()
    if cancel.is_set(): return 'ANNULE',None,'',0.0
    # Raw output is never part of the shared report. Temporary file avoids pipe deadlocks.
    with contextlib.ExitStack() as stack:
        live=None
        if on_line is None:
            output=stack.enter_context(tempfile.TemporaryFile())
        else:
            directory=stack.enter_context(tempfile.TemporaryDirectory(prefix='orbit-live-'))
            path=os.path.join(directory,'stdout.log')
            output=stack.enter_context(open(path,'w+b',buffering=0))
            reader=stack.enter_context(open(path,'rb',buffering=0))
            live=LiveLines(reader,on_line)
        opts = {'creationflags':subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP} if os.name=='nt' else {'start_new_session':True}
        with subprocess.Popen([str(a) for a in args],cwd=root,env=env,stdout=output,stderr=subprocess.STDOUT,**opts) as p:
            state=None
            monitor=start_monitor(p.pid) if metrics_out is not None else None
            next_sample=start
            while p.poll() is None:
                now=time.monotonic()
                if live is not None: live.poll()
                if progress is not None: progress.poll()
                if monitor is not None and now>=next_sample:
                    monitor.sample(); next_sample=now+.5
                if os.fstat(output.fileno()).st_size>MAX_OUTPUT:
                    state='ECHEC'; break
                if defer_cancel:
                    time.sleep(.1)
                elif cancel.wait(.1): state='ANNULE'; break
                if time.monotonic()-start>timeout: state='DELAI_DEPASSE'; break
            if state: stop_child(p)
            if metrics_out is not None:
                metrics_out.update(monitor.metrics() if monitor is not None else {'resource_samples':0})
            code=p.wait()
            if live is not None: live.poll(final=True)
            if progress is not None: progress.poll()
            if os.fstat(output.fileno()).st_size>MAX_OUTPUT and state is None: state='ECHEC'
            output.seek(0,os.SEEK_END); output.seek(max(0,output.tell()-1024*1024))
            raw=normalize_output(output.read().decode('utf-8',errors='replace'))
    return state or ('OK' if code==0 else 'ECHEC'),code,raw,round(time.monotonic()-start,3)


