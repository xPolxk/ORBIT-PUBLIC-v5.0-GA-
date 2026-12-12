"""One bounded, serial background worker. No Qt and no cross-thread connection.

Only the owning caller submits and consumes results. At most one operation is
outstanding; the interface can coalesce scan/tick requests without a backlog.
"""
from dataclasses import dataclass
from queue import Queue, Empty
from threading import Thread, Lock
import logging


@dataclass(frozen=True)
class Result:
    name: str
    value: object = None
    error: Exception | None = None


class WorkerInitializationError(RuntimeError):
    pass


class SerialWorker:
    def __init__(self, initialize=lambda: None, finalize=lambda: None, logger=None, *, lazy=False):
        self._initialize, self._finalize = initialize, finalize
        self._logger = logger or logging.getLogger(__name__)
        self._jobs, self._results = Queue(1), Queue(1)
        self.busy = False
        self.closed = False
        self._thread = None
        if not lazy:
            self._start()

    def _start(self):
        thread = Thread(target=self._run, name='ORBIT-collecte', daemon=True)
        thread.start()
        self._thread = thread

    def submit(self, name, fn):
        if self.closed or self.busy:
            return False
        if self._thread is None:
            # Start before accepting a job: a failed thread launch leaves
            # no outstanding operation and the next request can retry.
            self._start()
        self.busy = True
        self._jobs.put_nowait((name, fn))
        return True

    def poll(self):
        try:
            result = self._results.get_nowait()
        except Empty:
            return None
        self.busy = False
        return result

    def close(self, timeout=1):
        if self.busy:
            return False  # Never abandon an outstanding operation silently.
        if not self.closed:
            self.closed = True
            if self._thread is not None:
                self._jobs.put_nowait(None)
        if self._thread is None:
            return True
        self._thread.join(timeout)
        return not self._thread.is_alive()

    def _publish(self, result):
        self._results.put_nowait(result)
        return True

    def _run(self):
        failure = None
        try:
            self._initialize()
        except Exception as exc:
            self._logger.exception('Initialisation du worker impossible')
            failure = exc
        try:
            while True:
                job = self._jobs.get()
                if job is None:
                    return
                name, fn = job
                try:
                    if failure is not None:
                        raise WorkerInitializationError('Initialisation du worker impossible') from failure
                    result = Result(name, fn())
                except Exception as exc:
                    self._logger.exception('Tâche de fond échouée : %s', name)
                    result = Result(name, error=exc)
                if not self._publish(result):
                    return
                # The queue owns the result until poll(). Do not retain the
                # last job, its closure, or a potentially large result while idle.
                del job, fn, result
        finally:
            if failure is None:
                try:
                    self._finalize()
                except Exception:
                    self._logger.exception('Fin du worker impossible')


class RetirableReadWorker(SerialWorker):
    """Read-only jobs only. Discard late results and exit after native I/O.

    Never use for the persistent writer or an export. No forced termination.
    """
    def __init__(self, *, logger=None):
        self._publication_lock = Lock()
        self._retiring = False
        super().__init__(logger=logger, lazy=True)

    def _publish(self, result):
        with self._publication_lock:
            if self._retiring:
                return False
            return super()._publish(result)

    def retire(self):
        with self._publication_lock:
            if self._retiring:
                return
            self._retiring = self.closed = True
            self.busy = False
            try:
                self._results.get_nowait()
            except Empty:
                pass
            if self._thread is not None:
                try:
                    self._jobs.get_nowait()
                except Empty:
                    pass
                self._jobs.put_nowait(None)


class ReadOnlyWorker:
    """At most one active and one quarantined thread per read lane.

    Owner-thread API. The timeout is observational, not native cancellation.
    No third concurrent thread if both are stalled. Once the quarantined
    thread exits, the recovery budget is available again.
    """
    def __init__(self, *, logger=None, timeout=120, clock=None):
        import time
        self._logger = logger
        self._clock = clock or time.monotonic
        self._timeout = timeout
        self._current = RetirableReadWorker(logger=logger)
        self._retired = None
        self._started = None
        self._name = None
        self.closed = False

    @property
    def _thread(self):
        return self._current._thread

    @property
    def quarantined(self):
        return self._retired is not None and self._retired.is_alive()

    @property
    def busy(self):
        return self._current.busy

    def submit(self, name, fn):
        if self.closed or not self._current.submit(name, fn):
            return False
        self._started, self._name = self._clock(), name
        return True

    def poll(self):
        if self.closed:
            return None
        if self._retired is not None and not self._retired.is_alive():
            self._retired = None
        result = self._current.poll()
        if result is not None:
            self._started = self._name = None
            return result
        if (self.busy and self._retired is None and self._started is not None
                and self._clock() - self._started >= self._timeout):
            name = self._name
            old = self._current
            old.retire()
            self._retired = old._thread
            self._current = RetirableReadWorker(logger=self._logger)
            self._started = self._name = None
            return Result(name, error=TimeoutError('Lecture locale trop longue ; résultat abandonné.'))
        return None

    def close(self, timeout=.2):
        import time
        self.closed = True
        self._current.retire()
        deadline = time.monotonic() + max(0, timeout)
        threads = [t for t in (self._thread, self._retired) if t is not None]
        for thread in threads:
            thread.join(max(0, deadline-time.monotonic()))
        return not any(thread.is_alive() for thread in threads)
