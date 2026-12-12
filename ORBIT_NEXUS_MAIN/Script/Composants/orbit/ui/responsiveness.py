"""Bounded UI work and local, opt-in timing; no user content or telemetry."""
from contextlib import contextmanager
from functools import wraps
import math
import time

SEARCH_DEBOUNCE_MS=140
SCROLL_QUIET_S=.35
PROBE_INTERVAL_MS=100
PROBE_SECONDS=8

@contextmanager
def batch_tree(tree):
    """One visible update and no intermediate selection callbacks.

    Restore the caller's exact state even on error or nested use.
    """
    enabled=tree.updatesEnabled()
    blocked=tree.blockSignals(True)
    try:
        tree.setUpdatesEnabled(False)
        yield
    finally:
        try: tree.blockSignals(blocked)
        finally: tree.setUpdatesEnabled(enabled)


def history_interacting(window, now=None):
    if (time.monotonic() if now is None else now)-getattr(window,'_history_interaction_at',float('-inf'))<SCROLL_QUIET_S:
        return True
    tree=getattr(window,'tree',None)
    return tree is not None and tree.verticalScrollBar().isSliderDown() is True


class EventLoopProbe:
    """Timer lateness is a proxy for GUI event-loop stalls, not input-to-pixel."""
    def __init__(self,now):
        self.start=self.last=now
        self.samples=[]
        self.operations={}

    def tick(self,now):
        self.samples.append(max(0,(now-self.last)*1000-PROBE_INTERVAL_MS))
        self.last=now
        return now-self.start>=PROBE_SECONDS

    def record(self,operation,elapsed):
        if operation not in ('navigation','historique','thème','processus','statistiques') or not math.isfinite(elapsed) or elapsed<0:
            return
        count,peak=self.operations.get(operation,(0,0.))
        self.operations[operation]=(count+1,max(peak,elapsed*1000))

    def summary(self):
        ordered=sorted(self.samples)
        if not ordered: return 'Aucun échantillon.'
        p95=ordered[max(0,math.ceil(.95*len(ordered))-1)]
        summary=(f'{len(ordered)} échantillons · retard p95 {p95:.1f} ms · maximum {ordered[-1]:.1f} ms · '
                 f'{sum(v>=100 for v in ordered)} retard(s) ≥ 100 ms. Mesure du timer UI, pas du délai clic → pixels.')
        for name,(count,peak) in sorted(self.operations.items()):
            summary+=f'\n{name} : {count} appel(s), maximum synchrone {peak:.1f} ms'
        return summary


def timed(operation):
    """Measure only while an explicitly requested probe is active."""
    def decorate(fn):
        @wraps(fn)
        def wrapped(window,*args,**kwargs):
            probe=getattr(window,'_latency_probe',None)
            if not isinstance(probe,EventLoopProbe): return fn(window,*args,**kwargs)
            start=time.monotonic()
            try: return fn(window,*args,**kwargs)
            finally: probe.record(operation,time.monotonic()-start)
        return wrapped
    return decorate
