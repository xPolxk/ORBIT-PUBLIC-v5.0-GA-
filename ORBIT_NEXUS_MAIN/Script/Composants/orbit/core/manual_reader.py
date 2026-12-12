"""One voluntary read-only import, then explicit serialized writer admission."""
from dataclasses import dataclass
import time
from orbit.core.worker import ReadOnlyWorker


@dataclass(frozen=True)
class Task:
    db: object
    rules: object
    read: object
    commit: object
    done: object
    failed: object
    cancel: object = None
    read_only: bool = False


class ManualReader:
    def __init__(self):
        self.worker=ReadOnlyWorker()
        self.task=None
        self.result=None
        self.valid=False
        self.started=None
        self.warned=False

    @property
    def busy(self):
        return self.task is not None

    def submit(self,task):
        if self.busy or self.worker.closed: return False
        read_fn = task.read
        def read():
            try:
                return read_fn()
            except Exception:
                raise RuntimeError('Lecture locale impossible ; détail sensible masqué.') from None
        if not self.worker.submit('lecture volontaire',read): return False
        self.task,self.valid=task,True
        self.started=time.monotonic(); self.warned=False
        return True

    def invalidate(self):
        if self.valid and self.task is not None and self.task.cancel is not None:
            self.task.cancel()
        self.valid=False
        if self.result is not None:
            self.task=self.result=None

    def slow_notice(self, *, now=None):
        now=time.monotonic() if now is None else now
        if (self.busy and self.valid and self.result is None and self.started is not None
                and not self.warned and now>=self.started+120):
            self.warned=True
            return True
        return False

    def poll(self,valid,admit):
        if self.task is None: return
        if self.valid and not valid(self.task):
            self.invalidate()
            if self.task is None: return
        if self.result is None:
            self.result=self.worker.poll()
        if self.result is None: return
        task,result=self.task,self.result
        if not self.valid or not valid(task):
            self.task=self.result=None
        elif result.error is not None:
            self.task=self.result=None
            task.failed(result.error)
        elif task.read_only:
            # Clear before callback: a dialog may enter a nested Qt event loop.
            self.task=self.result=None
            task.done(result.value)
        elif admit(task,result.value):
            self.task=self.result=None

    def close(self, timeout=.2):
        self.invalidate()
        self.task = self.result = None
        return self.worker.close(timeout=timeout)
