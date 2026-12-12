"""Local analytics, based only on dated traces and measured foreground intervals.
No retroactive interpolation, no key/click/title content. Dates use local time.
"""
from datetime import date, datetime, time, timedelta
from orbit.core.db import connection
import math
import heapq
from collections import Counter
from bisect import bisect_right
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from orbit.core.history import QueryCancelled

MAX_SPAN = 300.0


def ensure_schema(con):
    con.execute('''CREATE TABLE IF NOT EXISTS usage_spans (
        id INTEGER PRIMARY KEY, session TEXT NOT NULL, app TEXT NOT NULL,
        start REAL NOT NULL, end REAL NOT NULL CHECK(end > start))''')
    con.execute('CREATE INDEX IF NOT EXISTS idx_usage_end ON usage_spans(end)')
    con.execute('CREATE INDEX IF NOT EXISTS idx_usage_session ON usage_spans(session,id DESC)')


def record_intervals(db, intervals):
    """Atomic batch of original samples; never interpolate across gaps."""
    intervals = tuple(intervals)
    for session, app, start, end in intervals:
        if not app or not all(math.isfinite(x) for x in (start, end)) or not 0 < end-start <= 2.5:
            raise ValueError('Intervalle non mesuré ou invalide.')
    if not intervals:
        return
    with connection(db,existing=True) as con:
        con.execute('BEGIN IMMEDIATE')
        # Cache only the last row of each session for this transaction. Flush
        # a dirty row before inserting its successor; insert order stays intact.
        last_rows = {}
        dirty = set()
        def flush(session):
            if session in dirty:
                rid, _, _, end = last_rows[session]
                con.execute('UPDATE usage_spans SET end=? WHERE id=?', (end,rid))
                dirty.remove(session)
        for session, app, start, end in intervals:
            if session not in last_rows:
                last_rows[session] = con.execute('SELECT id,app,start,end FROM usage_spans WHERE session=? ORDER BY id DESC LIMIT 1', (session,)).fetchone()
            last = last_rows[session]
            if last and last[1] == app and last[3] == start and end-last[2] <= MAX_SPAN:
                last_rows[session] = (last[0], app, last[2], end)
                dirty.add(session)
            else:
                flush(session)
                cursor = con.execute('INSERT INTO usage_spans(session,app,start,end) VALUES(?,?,?,?)', (session,app,start,end))
                last_rows[session] = (cursor.lastrowid, app, start, end)
        for session in tuple(dirty):
            flush(session)


def record_interval(db, session, app, start, end):
    record_intervals(db, [(session, app, start, end)])


def day_bounds(day):
    return (datetime.combine(day,time.min).timestamp(), datetime.combine(day+timedelta(days=1),time.min).timestamp())


def period_bounds(day, period):
    if period == '7 jours':
        first = day-timedelta(days=6)
    elif period == '30 jours':
        first = day-timedelta(days=29)
    elif period == '365 jours':
        first = day-timedelta(days=364)
    else:
        first = day
    return day_bounds(first)[0], day_bounds(day)[1]


def _summary(con, start, end, *, cancelled=lambda:False, measured=None):
    cats = con.execute('SELECT category,count(*) FROM events WHERE event_time>0 AND event_time>=? AND event_time<? GROUP BY category ORDER BY count(*) DESC',(start,end)).fetchall()
    if measured is None:
        measured = _measure(con, [start,end], [start,end], [''], cancelled)
    apps = sorted(((app,seconds) for app,seconds,_ in measured['apps']),key=lambda r:(-r[1],r[0]))
    return {'traces':sum(n for _,n in cats),'categories':cats,'apps':apps,'seconds':measured['seconds']}


def summary(db, start, end):
    with connection(db,readonly=True,timeout=1) as con:
        con.execute('BEGIN')
        return _summary(con,start,end)


def previous_period(db, day, period):
    """Previous equally long calendar interval, including DST transitions."""
    days={'Jour':1,'7 jours':7,'30 jours':30,'365 jours':365}.get(period,1)
    last=day-timedelta(days=days)
    start,end=period_bounds(last,period)
    return last, summary(db,start,end)


def _timeline(con, day, limit=5000, *, quarter=0):
    if quarter not in range(5) or limit < 1:
        raise ValueError('Plage ou limite invalide.')
    start,end=day_bounds(day)
    if quarter:
        midnight=datetime.combine(day,time.min)
        start=(midnight+timedelta(hours=6*(quarter-1))).timestamp()
        end=(midnight+timedelta(hours=6*quarter)).timestamp()
    rows=con.execute('SELECT app,max(start,?),min(end,?) FROM usage_spans WHERE end>? AND start<? ORDER BY start,id LIMIT ?', (start,end,start,end,limit+1)).fetchall()
    return start,end,rows[:limit],len(rows)>limit


def day_timeline(db, day, limit=5000, *, quarter=0):
    with connection(db,readonly=True,timeout=1) as con:
        return _timeline(con,day,limit,quarter=quarter)


def event_tracks(con, start, end, *, bins=24, limit=200, cancelled=lambda:False):
    """Count actual dated records per source over equal elapsed-time bins.
    Counts are not measured duration or evidence of continuous observation.
    Fixed source IDs and bounded detail rows; no paths or notes copied.
    """
    from orbit.core import explorer
    if not (math.isfinite(start) and math.isfinite(end) and 0<end-start<=90000 and type(bins) is int and 1<=bins<=96 and type(limit) is int and 1<=limit<=200):
        raise ValueError('Plage ou limite invalide.')
    if cancelled(): raise QueryCancelled('Analyse annulée.')
    width=(end-start)/bins; groups={}; details=[]; count=0
    for rid,source,category,stamp in con.execute('SELECT id,source,category,event_time FROM events WHERE event_time>0 AND event_time>=? AND event_time<? ORDER BY event_time DESC,id DESC',(start,end)):
        if cancelled(): raise QueryCancelled('Analyse annulée.')
        sid=explorer.source_id(source)
        bucket=min(bins-1,max(0,int((stamp-start)/width)))
        counts=groups.setdefault(sid,[0]*bins); counts[bucket]+=1
        count+=1
        if len(details)<limit:
            evidence=explorer.explain(source,category,stamp)
            details.append((rid,stamp,sid,evidence.evidence_class,evidence.timestamp_kind))
    if cancelled(): raise QueryCancelled('Analyse annulée.')
    return {'start':start,'end':end,'bins':bins,'groups':tuple((sid,tuple(groups[sid])) for sid in explorer.LABELS if sid in groups),
            'records':count,'details':tuple(details),'limited':count>limit}


def _day_counts(con, first, last):
    start,end=day_bounds(first)[0],day_bounds(last)[1]
    return dict(con.execute("SELECT date(event_time,'unixepoch','localtime'),count(*) FROM events WHERE event_time>0 AND event_time>=? AND event_time<? GROUP BY 1",(start,end)))


def day_counts(db, first, last):
    """Only dated traces; aggregate with SQLite's localtime conversion."""
    with connection(db,readonly=True,timeout=1) as con:
        return _day_counts(con,first,last)


def _hour_counts(con, day):
    start,end=day_bounds(day)
    counts=dict(con.execute("SELECT strftime('%H',event_time,'unixepoch','localtime'),count(*) FROM events WHERE event_time>0 AND event_time>=? AND event_time<? GROUP BY 1",(start,end)))
    return [counts.get(f'{h:02d}',0) for h in range(24)]


def hour_counts(db, day):
    with connection(db,readonly=True,timeout=1) as con:
        return _hour_counts(con,day)


def duration(seconds):
    seconds=max(0,int(seconds))
    return f'{seconds//3600} h {(seconds%3600)//60:02d} min {seconds%60:02d} s'



def screen_time(con, day, period, cancelled=lambda:False):
    """Union of measured spans, no extrapolation from event references.
    Conflicting simultaneous apps contribute to total but not a specific app.
    Gaps are unknown, not idle. Work is bounded by the selected period.
    """
    days={'Jour':1,'7 jours':7,'30 jours':30,'365 jours':365}.get(period,1)
    first=day-timedelta(days=days-1)
    daily=[day_bounds(first+timedelta(days=i))[0] for i in range(days+1)]
    start,end=daily[0],daily[-1]
    if days==1:
        bins=[start]; tick=start+3600
        while tick<end:
            bins.append(tick); tick+=3600
        bins.append(end)
        labels=[datetime.fromtimestamp(t).strftime('%H:%M') for t in bins[:-1]]
    else:
        bins=daily; labels=[(first+timedelta(days=i)).strftime('%d/%m') for i in range(days)]
    return _measure(con,bins,daily,labels,cancelled)


def _measure(con,bins,daily,labels,cancelled):
    """Shared interval union, with gaps described only as missing measurements."""
    if cancelled(): raise QueryCancelled('Analyse annulée.')
    start,end=daily[0],daily[-1]
    days=len(daily)-1
    if not (math.isfinite(start) and math.isfinite(end) and start<end):
        raise ValueError('Plage invalide.')
    amounts=[0.0]*(len(bins)-1); day_amounts=[0.0]*days
    totals=Counter(); sessions=Counter(); active=Counter(); heap=[]
    conflict=0.0; last_app=None; last_end=None
    gap_count=0; gap_seconds=0.0; largest_gap=0.0; gap_start=None; gap_end=None
    def account(a,b):
        nonlocal conflict,last_app,last_end,gap_count,gap_seconds,largest_gap,gap_start,gap_end
        if b<=a: return
        if not active:
            gap_seconds+=b-a
            if gap_end!=a:
                gap_count+=1; gap_start=a
            gap_end=b
            largest_gap=max(largest_gap,b-gap_start)
            return
        app=next(iter(active)) if len(active)==1 else None
        if app is None: conflict+=b-a
        else:
            totals[app]+=b-a
            if last_app!=app or last_end!=a: sessions[app]+=1
        last_app,last_end=app,b
        for edges,values in ((bins,amounts),(daily,day_amounts)):
            idx=max(0,bisect_right(edges,a)-1)
            while idx<len(values) and edges[idx]<b:
                values[idx]+=max(0,min(b,edges[idx+1])-max(a,edges[idx])); idx+=1
    cursor=con.execute('SELECT app,start,end FROM usage_spans WHERE end>? AND start<? ORDER BY start,id',(start,end))
    point=start; serial=0
    def advance(stop):
        nonlocal point
        popped=0
        while heap and heap[0][0]<=stop:
            if popped%256==0 and cancelled(): raise QueryCancelled('Analyse annulée.')
            popped+=1
            boundary,_,app=heapq.heappop(heap)
            account(point,boundary); point=boundary
            active[app]-=1
            if not active[app]: del active[app]
        account(point,stop); point=stop
    for app,a,b in cursor:
        if cancelled(): raise QueryCancelled('Analyse annulée.')
        if not isinstance(app,str) or not app or not all(type(x) in (float,int) and math.isfinite(x) for x in (a,b)) or b<=a: continue
        a,b=max(start,a),min(end,b)
        advance(a); serial+=1; active[app]+=1; heapq.heappush(heap,(b,serial,app))
    advance(end)
    if cancelled(): raise QueryCancelled('Analyse annulée.')
    total=sum(amounts); observed=sum(v>0 for v in day_amounts)
    return {'seconds':total,'observed_days':observed,'calendar_days':days,'mean':total/observed if observed else None,
            'apps':[(app,secs,sessions[app]) for app,secs in totals.most_common()],
            'ambiguous_seconds':conflict,'bins':list(zip(labels,amounts)),
            'unmeasured_seconds':gap_seconds,'gap_count':gap_count,'largest_gap_seconds':largest_gap}

@dataclass(frozen=True)
class ViewRequest:
    db: Path
    mode: str
    day: date
    period: str = 'Jour'
    quarter: int = 0
    month: tuple[int,int] | None = None
    screen: bool = False
    event_tracks: bool = False


def query_view(req, cancelled=lambda:False):
    """All values on a page share one read-only SQLite snapshot, no Qt."""
    if req.mode not in ('stats','timeline','calendar'):
        raise ValueError('Analyse inconnue.')
    if cancelled():
        raise QueryCancelled('Analyse annulée.')
    try:
        with connection(req.db,readonly=True,timeout=1) as con:
            con.set_progress_handler(lambda:int(cancelled()),1000)
            con.execute('BEGIN')
            start,end=period_bounds(req.day,req.period if req.mode=='stats' else 'Jour')
            current_screen=screen_time(con,req.day,req.period,cancelled) if req.mode=='stats' and req.screen else None
            result={'summary':_summary(con,start,end,cancelled=cancelled,measured=current_screen)}
            if req.mode=='timeline':
                result['timeline']=_timeline(con,req.day,quarter=req.quarter)
                if req.event_tracks:
                    a,b,_,_=result['timeline']
                    result['tracks']=event_tracks(con,a,b,cancelled=cancelled)
            else:
                result['hours']=_hour_counts(con,req.day)
                if req.mode=='stats':
                    days={'Jour':1,'7 jours':7,'30 jours':30,'365 jours':365}.get(req.period,1)
                    last=req.day-timedelta(days=days)
                    previous_screen=screen_time(con,last,req.period,cancelled) if req.screen else None
                    result['previous']=(last,_summary(con,*period_bounds(last,req.period),cancelled=cancelled,measured=previous_screen))
                    if req.screen:
                        result['screen']=current_screen
                        result['previous_screen']=previous_screen
                else:
                    first=date(*(req.month or (req.day.year,req.day.month)),1)
                    last=(first.replace(day=28)+timedelta(days=4)).replace(day=1)-timedelta(days=1)
                    result['calendar']=_day_counts(con,first,last)
        if cancelled():
            raise QueryCancelled('Analyse annulée.')
        return result
    except sqlite3.OperationalError:
        if cancelled():
            raise QueryCancelled('Analyse annulée.') from None
        raise
