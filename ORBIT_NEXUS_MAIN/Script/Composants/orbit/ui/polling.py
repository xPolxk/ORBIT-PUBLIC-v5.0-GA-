"""Owner-thread polling budget. No collection/sampling interval is changed."""

import time

ACTIVE_MS = 35
LONG_JOB_MS = 100
BURST_SECONDS = .5
IDLE_MS = 500


def pending(window):
    if (getattr(window, '_writer_finalizing', False)
            or getattr(window, '_pending_stop', False)
            or getattr(window, '_pending_scan', None) is not None
            or getattr(window, '_chrome_request', None) is not None):
        return True
    return any(getattr(getattr(window, name, None), 'busy', False) for name in (
        '_worker', '_history_reader', '_analytics_reader', '_process_reader',
        '_chrome_reader', '_export_worker', '_manual_reader'))


def set_active(window, active):
    # setInterval on a stopped QTimer does not start it. Only change when
    # necessary: repeated rearming during jobs could postpone result delivery.
    timer = getattr(window, 'worker_timer', None)
    if timer is not None:
        interval = ACTIVE_MS if active else IDLE_MS
        if timer.interval() != interval:
            timer.setInterval(interval)
            if active: window._poll_burst_at=time.monotonic()
        elif active and not hasattr(window,'_poll_burst_at'):
            window._poll_burst_at=time.monotonic()


def settle(window, active):
    """Fast delivery for short work; back off on a long-running read/write."""
    if not active:
        set_active(window,False)
        return
    timer=getattr(window,'worker_timer',None)
    if timer is None: return
    now=time.monotonic()
    if not hasattr(window,'_poll_burst_at'): window._poll_burst_at=now
    interval=LONG_JOB_MS if now-window._poll_burst_at>=BURST_SECONDS else ACTIVE_MS
    if timer.interval()!=interval: timer.setInterval(interval)
