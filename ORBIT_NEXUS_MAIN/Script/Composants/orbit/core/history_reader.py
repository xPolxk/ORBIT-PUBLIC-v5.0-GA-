"""Single-owner, latest-request-only history reader. Never writes to SQLite."""
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from datetime import date
from orbit.core import history
from orbit.core.worker import ReadOnlyWorker


@dataclass(frozen=True)
class Request:
    db: Path
    filters: history.Filters
    page: int
    now: float
    today: date


@dataclass(frozen=True)
class Outcome:
    request: object
    value: object = None
    error: Exception | None = None


class LatestReader:
    """At most one active operation and one replacement, never a backlog.

    All public methods run on the UI owner thread. Cancellation is cooperative;
    a slow filesystem can still delay the old read. No Qt objects cross threads.
    """
    def __init__(self, query):
        self._query = query
        self._worker = ReadOnlyWorker()
        self._active = None
        self._pending = None
        self._cancel = None
        self.closed = False
        self._launch_error = None

    @property
    def busy(self):
        return self._active is not None or self._pending is not None or self._launch_error is not None

    def request(self, req):
        if self.closed:
            return False
        self.invalidate()
        self._pending = req
        self._start()
        return True

    def invalidate(self):
        self._pending = None
        self._launch_error = None
        if self._cancel is not None:
            self._cancel.set()

    def _start(self):
        if self.closed or self._active is not None or self._pending is None:
            return
        req, self._pending = self._pending, None
        cancelled = Event()
        query = self._query
        def read():
            try:
                return Outcome(req, query(req, cancelled.is_set))
            except Exception as exc:
                return Outcome(req, error=exc)
        try:
            accepted = self._worker.submit('lecture locale', read)
        except Exception:
            accepted = False
        if not accepted:
            self._launch_error = Outcome(req, error=RuntimeError('Lecteur d’historique indisponible.'))
            return
        self._active, self._cancel = req, cancelled

    def poll(self):
        if self._launch_error is not None:
            outcome, self._launch_error = self._launch_error, None
            return outcome
        if self._active is None:
            return None
        result = self._worker.poll()
        if result is None:
            return None
        req, cancel = self._active, self._cancel
        cancelled = cancel.is_set()
        self._active = self._cancel = None
        if isinstance(result.error, TimeoutError):
            # Instruct a quarantined SQLite operation to cancel if it resumes.
            cancel.set()
        self._start()
        if cancelled or self.closed:
            return None
        return Outcome(req, error=result.error) if result.error else result.value

    def close(self, timeout=.2):
        self.closed = True
        self.invalidate()
        # Retired daemon exits after native I/O returns; no late result.
        self._active = self._cancel = None
        return self._worker.close(timeout=timeout)


class HistoryReader(LatestReader):
    def __init__(self, query=history.query_page):
        super().__init__(lambda req, cancelled: query(req.db, req.filters, req.page,
            today=req.today, now=req.now, include_ids=True, cancelled=cancelled))
