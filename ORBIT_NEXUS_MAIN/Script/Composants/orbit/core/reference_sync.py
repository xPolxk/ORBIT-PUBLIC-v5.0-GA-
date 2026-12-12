"""Bounded reference reader. No database access until explicit writer admission."""
from dataclasses import dataclass
import time
from orbit.core.worker import ReadOnlyWorker


@dataclass(frozen=True)
class Request:
    source: str
    path: object
    db: object
    rules: object
    revision: int


class ReferenceReader:
    def __init__(self):
        self.worker = ReadOnlyWorker()
        self.revision = 0
        self.request = None
        self.ready = None
        self.committed = {}
        self.started=None
        self.warned=False

    def invalidate(self):
        self.revision += 1
        self.ready = None
        self.committed.clear()

    def submit(self, source, path, db, rules, read):
        if self.request is not None or self.ready is not None:
            return False
        request = Request(source,path,db,rules,self.revision)
        def safe_read():
            try:
                return read(path,rules)
            except Exception:
                # No private file names or parser text in worker log.
                raise RuntimeError('Source locale indisponible ou instable.') from None
        if not self.worker.submit(source,safe_read):
            return False
        self.request = request
        self.started=time.monotonic()
        self.warned=False
        return True

    def slow_notice(self, *, now=None):
        now=time.monotonic() if now is None else now
        if (self.request is not None and self.request.revision==self.revision
                and self.started is not None and not self.warned and now>=self.started+120):
            self.warned=True
            return True
        return False

    def poll(self):
        result = self.worker.poll()
        if result is None:
            return
        request,self.request = self.request,None
        if request is not None and request.revision == self.revision:
            self.ready = (request,result)

    def take(self, valid, admit, failed):
        if self.ready is None:
            return
        request,result = self.ready
        if request.revision != self.revision or not valid(request):
            self.ready = None
        elif result.error is not None:
            self.ready = None
            failed(request)
        elif admit(request,result.value):
            self.ready = None

    def already_committed(self, request, batch):
        return self.committed.get(request.source) == (request,batch)

    def mark_committed(self, request, batch):
        if request.revision == self.revision:
            self.committed[request.source]=(request,batch)

    def close(self, timeout=.2):
        self.invalidate()
        self.request = None
        return self.worker.close(timeout=timeout)


class ReferenceGroup:
    """Independent, bounded read lanes; one stalled source cannot block the other."""
    def __init__(self):
        self.lanes={source:ReferenceReader() for source in ('VLC','Steam')}

    def invalidate(self):
        for lane in self.lanes.values(): lane.invalidate()

    def close(self, timeout=.2):
        deadline = time.monotonic() + max(0, timeout)
        results = [lane.close(timeout=max(0, deadline-time.monotonic()))
                   for lane in self.lanes.values()]
        return all(results)
