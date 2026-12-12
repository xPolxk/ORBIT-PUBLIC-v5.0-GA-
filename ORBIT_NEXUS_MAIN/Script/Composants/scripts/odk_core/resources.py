"""Bounded, opt-in measurement of an ODK-owned child tree. No names or PIDs exported."""
import math
import time

MIB = 1024 * 1024


class TreeMonitor:
    def __init__(self, pid, *, backend=None, clock=time.monotonic):
        if backend is None:
            import psutil as backend
        self.backend = backend
        self.clock = clock
        self.root = backend.Process(pid)
        self.identity = self.root.create_time()
        self.cores = max(1, backend.cpu_count() or 1)
        self.previous = None
        self.last = None
        self.samples = 0
        self.gaps = 0
        self.rss_initial = self.rss_peak = self.rss_last = 0
        self.cpu_peak = self.cpu_delta = self.cpu_wall = 0.0
        self.cpu_intervals = self.cpu_gaps = 0

    def sample(self):
        now = self.clock()
        try:
            if not self.root.is_running() or self.root.create_time() != self.identity:
                self.gaps += 1
                self.previous = self.last = None
                return
            processes = [self.root, *self.root.children(recursive=True)]
            snapshot = {}; rss = 0
            for p in processes:
                with p.oneshot():
                    key = (p.pid, p.create_time())
                    if key in snapshot: continue
                    times = p.cpu_times(); cpu = times.user + times.system
                    mem = p.memory_info().rss
                    if not math.isfinite(cpu) or cpu < 0 or mem < 0:
                        raise ValueError('invalid counters')
                    snapshot[key] = cpu; rss += mem
        except (self.backend.Error, OSError, ValueError):
            # Never silently interpret unavailable counters as zero or bridge gaps.
            self.gaps += 1; self.previous = self.last = None; return
        if not self.samples: self.rss_initial = rss
        self.rss_peak = max(self.rss_peak, rss); self.rss_last = rss; self.samples += 1
        if self.previous is not None and now > self.last:
            shared = snapshot.keys() & self.previous.keys()
            if shared and snapshot.keys() == self.previous.keys() and all(snapshot[k] >= self.previous[k] for k in shared):
                delta = sum(snapshot[k] - self.previous[k] for k in shared)
                elapsed = now-self.last
                self.cpu_delta += delta; self.cpu_wall += elapsed; self.cpu_intervals += 1
                self.cpu_peak = max(self.cpu_peak, min(100., 100*delta/elapsed/self.cores))
            else:
                self.cpu_gaps += 1
        self.previous = snapshot; self.last = now

    def metrics(self):
        result = {'resource_samples':self.samples, 'resource_gaps':self.gaps,
                  'tree_cpu_intervals':self.cpu_intervals, 'tree_cpu_gaps':self.cpu_gaps}
        if self.samples:
            result.update(tree_rss_initial_mib=round(self.rss_initial/MIB,3),
                          tree_rss_peak_mib=round(self.rss_peak/MIB,3),
                          tree_rss_last_mib=round(self.rss_last/MIB,3))
        if self.cpu_wall > 0:
            result.update(tree_cpu_mean_pct=round(min(100.,100*self.cpu_delta/self.cpu_wall/self.cores),3),
                          tree_cpu_peak_pct=round(self.cpu_peak,3),
                          tree_cpu_sampled_s=round(self.cpu_delta,3))
        return result


def start_monitor(pid):
    try:
        return TreeMonitor(pid)
    except (ImportError, OSError, ValueError):
        return None
    except Exception:
        # Optional probe must not abort a functional test (e.g. child already exited).
        return None
