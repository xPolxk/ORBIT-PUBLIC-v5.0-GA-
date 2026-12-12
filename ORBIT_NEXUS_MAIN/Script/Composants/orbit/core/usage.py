"""Durées indicatives de premier plan pendant la session volontaire.
Ne déduit jamais de durée depuis des traces historiques ou après une interruption.
"""
import ntpath
import time
import uuid
from collections import Counter


class Usage:
    MAX_GAP = 2.5  # timer nominal 1 seconde, ne pas compter veille / blocages

    def __init__(self, sink=None, *, track_totals=True):
        self.sink = sink
        self.track_totals = track_totals
        self.session = uuid.uuid4().hex
        self.previous_wall = None
        self.seconds = Counter()
        self.previous = None
        self.previous_instance = None

    def new_session(self):
        self.interrupt()
        self.session = uuid.uuid4().hex

    def interrupt(self):
        self.previous = None
        self.previous_instance = None
        self.previous_wall = None

    def sample(self, observation, now=None, wall=None):
        now = time.monotonic() if now is None else now
        wall = time.time() if wall is None else wall
        if observation is None or not observation.executable:
            self.interrupt()
            return
        # Même exécutable et même instance lorsqu’elle est connue, même si la fenêtre ou le dossier change.
        name = ntpath.basename(observation.executable).casefold()
        created=getattr(observation,'created',None)
        instance=(getattr(observation,'pid',None),created) if created is not None else None
        if self.previous is not None:
            last_name, last_time = self.previous
            elapsed = now - last_time
            if name == last_name and instance==self.previous_instance and 0 < elapsed <= self.MAX_GAP:
                if self.track_totals:
                    self.seconds[name] += elapsed
                # Refuse les sauts de l’horloge civile (veille, correction, DST sans effet sur epoch).
                if self.sink and self.previous_wall is not None:
                    wall_gap = wall - self.previous_wall
                    if 0 < wall_gap <= self.MAX_GAP and abs(wall_gap-elapsed) <= 0.25:
                        self.sink(self.session, name, self.previous_wall, wall)
        self.previous = name, now
        self.previous_instance = instance
        self.previous_wall = wall

    def flush(self):
        if isinstance(self.sink, IntervalBuffer):
            self.sink.flush()

    def flush_due(self):
        if isinstance(self.sink, IntervalBuffer):
            self.sink.flush_due()

    def ranked(self):
        return self.seconds.most_common()

    def clear(self):
        self.seconds.clear()
        self.interrupt()
        if isinstance(self.sink, IntervalBuffer):
            self.sink.discard()


class IntervalBuffer:
    """Bounded buffer, bound to its original database, retries atomic writes.

    At most 15 samples or 15 seconds of elapsed observation before flushing.
    No SQLite transaction is open between samples. On a write error the
    batch stays intact; subsequent samples cannot grow it indefinitely.
    """
    def __init__(self, path, write, clock=time.monotonic, delay=15):
        self.path, self.write, self.clock, self.delay = path, write, clock, delay
        self.pending = []
        self.destination = None
        self.started = None
        self.failed = False

    def __call__(self, session, app, start, end):
        dest = self.path()
        if self.pending and (self.failed or dest != self.destination or len(self.pending) >= 15
                             or sum(row[3]-row[2] for row in self.pending)+(end-start) > self.delay):
            self.flush()
        if not self.pending:
            self.destination, self.started = dest, self.clock()
        self.pending.append((session, app, start, end))
        self.flush_due()

    def flush_due(self):
        if self.pending and (self.failed or len(self.pending) >= 15 or self.clock()-self.started >= self.delay):
            self.flush()

    def flush(self):
        if self.pending:
            try:
                self.write(self.destination, tuple(self.pending))
            except Exception:
                self.failed = True
                raise
            self.discard()

    def discard(self):
        self.pending.clear()
        self.destination = self.started = None
        self.failed = False
