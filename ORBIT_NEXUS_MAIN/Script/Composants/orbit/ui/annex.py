"""Pure helpers for the experimental UI branch. Reads only, no collection."""
import math
import unicodedata
from orbit.core.db import connection
from orbit.core import history


def normalize(text):
    return ''.join(c for c in unicodedata.normalize('NFKD', text.casefold()) if not unicodedata.combining(c))


def ranked_commands(query, labels):
    """Stable accent-insensitive token / subsequence search."""
    tokens = normalize(query).split()
    def score(label):
        name = normalize(label)
        total = 0
        for token in tokens:
            if token in name:
                total += name.index(token)
            else:
                positions = []
                index = 0
                for char in token:
                    index = name.find(char, index)
                    if index < 0: return None
                    positions.append(index)
                    index += 1
                total += 100 + positions[-1] - positions[0]
        return total
    found = [(s, i, label) for i, label in enumerate(labels) if (s := score(label)) is not None]
    return [label for _, _, label in sorted(found)]


def filter_chips(scope, period, source, reliability):
    """Scope is always visible: resetting other chips never changes it."""
    result = [('scope', scope)]
    result.extend((key, value) for key, value in [('period', period), ('source', source), ('reliability', reliability)] if value and value != 'Tout')
    return result


def context_rows(db, stamp, *, limit=200, minutes=15, pivot_id=None):
    """Closest dated rows in a bounded window, then chronological display.

    Two indexed range reads avoid scanning/sorting a dense entire time window.
    An explicitly selected pivot must still exist in the same read snapshot.
    Proximity is only a display rule, never an association or evidence upgrade.
    """
    if type(stamp) not in (int, float) or not math.isfinite(stamp) or stamp <= 0 or history.event_datetime(stamp) is None:
        raise ValueError('Date inconnue ou non fiable.')
    if type(limit) is not int or not 1 <= limit <= 500:
        raise ValueError('Limite invalide.')
    if type(minutes) is not int or minutes not in (5, 15, 30):
        raise ValueError('Plage invalide.')
    if pivot_id is not None and (type(pivot_id) is not int or pivot_id <= 0):
        raise ValueError('Trace pivot invalide.')
    radius = minutes * 60
    cols = history.COLUMNS + ', id'
    with connection(db, readonly=True, timeout=1) as con:
        con.execute('BEGIN')
        pivot = None
        if pivot_id is not None:
            pivot = con.execute('SELECT '+cols+' FROM events WHERE id=? AND event_time=?', (pivot_id,stamp)).fetchone()
            if pivot is None:
                raise ValueError('La trace sélectionnée a changé ; relancez la lecture.')
        before = con.execute('SELECT '+cols+' FROM events WHERE event_time>0 AND event_time>=? AND event_time<? ORDER BY event_time DESC,id ASC LIMIT ?', (stamp-radius,stamp,limit+1)).fetchall()
        after = con.execute('SELECT '+cols+' FROM events WHERE event_time>=? AND event_time<=? AND (? IS NULL OR id<>?) ORDER BY event_time ASC,id DESC LIMIT ?', (stamp,stamp+radius,pivot_id,pivot_id,limit+1)).fetchall()
    candidates = before + after
    candidates.sort(key=lambda r:(abs(r[1]-stamp),r[1],r[-1] if r[1]<stamp else -r[-1]))
    capacity = limit - int(pivot is not None)
    selected = candidates[:capacity] + ([pivot] if pivot is not None else [])
    selected.sort(key=lambda r:(r[1],r[-1]))
    return selected, len(candidates)>capacity


def inspector_fields(data):
    if not isinstance(data,(list,tuple)) or len(data)!=7:
        return None
    stamp, name, path, category, source, reliability, note = data
    from orbit.core.explorer import describe_source
    from orbit.core.trace_paths import path_role, recorded_drive
    from orbit.collectors.details import CAT_DOWNLOAD
    path_label='URL d’origine' if category==CAT_DOWNLOAD else 'Chemin'
    return (('Élément', name), ('Date indicative', stamp), (path_label, path or 'Non fourni'), ('Nature du chemin', path_role(path, source, category)), ('Lecteur enregistré', recorded_drive(path) or 'Non fourni / non applicable'), ('Catégorie', category), ('Source', source), ('Fiabilité', reliability), ('Remarque', note or '—'), ('Provenance', describe_source(source, category)))


def export_selection(db, destination, ids, *, anonymize=True):
    """Export only explicit IDs, no writes to the history, no partial CSV."""
    import csv, os, tempfile
    from pathlib import Path
    ids=tuple(dict.fromkeys(ids))
    if not ids or len(ids)>history.PAGE_SIZE or any(type(i) is not int or i<=0 for i in ids):
        raise ValueError('Sélection invalide.')
    destination=history.checked_export_destination(db,destination,'.csv')
    with connection(db,readonly=True,timeout=1) as con:
        rows=con.execute('SELECT '+history.COLUMNS+' FROM events WHERE id IN ('+','.join('?' for _ in ids)+') ORDER BY event_time DESC,id DESC',ids).fetchall()
    if len(rows)!=len(ids): raise ValueError('La sélection a changé ; relancez l’export.')
    temp=None
    try:
        with tempfile.NamedTemporaryFile('w',encoding='utf-8-sig',newline='',dir=destination.parent,prefix='.orbit-selection-',suffix='.tmp',delete=False) as f:
            temp=Path(f.name); writer=csv.writer(f,delimiter=';')
            writer.writerow(['Date et heure','Élément','Chemin complet','Catégorie','Source','Fiabilité','Remarque'])
            for path,stamp,source,name,cat,rel,note in rows:
                dt=history.event_datetime(stamp)
                if anonymize: path=name=note=''
                writer.writerow([history.csv_safe(v) for v in (dt.isoformat(sep=' ',timespec='seconds') if dt else history.UNKNOWN_DATE,name,path,cat,source,rel,note)])
            f.flush(); os.fsync(f.fileno())
        history.checked_export_destination(db,destination,'.csv')
        os.replace(temp,destination)
        return len(rows)
    finally:
        if temp is not None and temp.exists(): temp.unlink()


def weekly_summary(db, day):
    """Two adjacent calendar weeks. No claim of comparable coverage."""
    from datetime import timedelta
    from orbit.core import analytics
    from orbit.collectors import sources
    first=day-timedelta(days=6); previous=first-timedelta(days=7)
    a=analytics.day_bounds(previous)[0]; b=analytics.day_bounds(first)[0]; c=analytics.day_bounds(day)[1]
    with connection(db,readonly=True,timeout=1) as con:
        con.execute('BEGIN')
        counts=[con.execute('SELECT count(*) FROM events WHERE event_time>0 AND event_time>=? AND event_time<?',(lo,hi)).fetchone()[0] for lo,hi in ((a,b),(b,c))]
        old=analytics.screen_time(con,first-timedelta(days=1),'7 jours'); current=analytics.screen_time(con,day,'7 jours')
        old_apps={name for name,_,_ in old['apps']}; apps=sorted({name for name,_,_ in current['apps']}-old_apps,key=str.casefold)
        files=con.execute('SELECT target_path,count(*) FROM events WHERE event_time>=? AND event_time<? AND event_time>0 AND category IN (?,?) AND target_path IS NOT NULL AND target_path<>\'\' GROUP BY target_path ORDER BY count(*) DESC,target_path LIMIT 5',(b,c,sources.CAT_FILE_OPENED,sources.CAT_MODIFIED)).fetchall()
    return {'counts':counts,'current_days':current['observed_days'],'previous_days':old['observed_days'],'new_apps':apps[:30],'more_apps':len(apps)>30,'files':files,'current_seconds':current['seconds'],'previous_seconds':old['seconds']}


def project_activity(db, root):
    """Read-only count of stored path references, not project duration."""
    import ntpath
    from orbit.core import trace_paths, explorer
    from orbit.core.volume_probe import probe_path
    from orbit.collectors import details
    def canonical(path):
        # Do not silently normalize traversal, aliases, streams or device paths.
        checked=probe_path(path)
        return ntpath.normcase(checked) if checked is not None else None
    root=canonical(root)
    if root is None: raise ValueError('Choisissez un dossier local absolu non ambigu.')
    prefix=root if root.endswith('\\') else root+'\\'
    def under(path):
        path=canonical(path)
        return int(path is not None and (path==root or path.startswith(prefix)))
    with connection(db,readonly=True,timeout=1) as con:
        con.create_function('annex_under',1,under)
        con.create_function('annex_valid_stamp',1,lambda value:int(explorer.utc_stamp(value) is not None))
        rows=trace_paths._bounded_rows(con,'SELECT count(*),sum(annex_valid_stamp(event_time)) FROM events WHERE category IS NOT ? AND annex_under(target_path)=1',(details.CAT_WEB,))
        return rows[0]


# Compatibility alias for existing callers; the core now owns the filter.
TimedFilters = history.TimedFilters

def graph_range(x1,x2,width,start,end,*,left=145,right=14):
    """Map a drag to an exact half-open time window; ignore clicks and margins."""
    span=width-left-right
    if span<=0 or end<=start or abs(x2-x1)<6 or not left<=x1<=width-right: return None
    a,b=sorted((x1,x2))
    low=start+(end-start)*max(0,min(1,(a-left)/span))
    high=start+(end-start)*max(0,min(1,(b-left)/span))
    return (low,high) if high>low else None


def query_page(db, filters, page=0, page_size=history.PAGE_SIZE, today=None, *, now=None, include_ids=False, cancelled=lambda:False):
    return history.query_page(db,filters,page,page_size,today,now=now,include_ids=include_ids,cancelled=cancelled)


def history_query_with_facets():
    """Reader-owned short-lived facet cache; never blocks the GUI thread."""
    import time
    cache_key=cache_value=None
    checked=0.0
    def query(db, filters, page=0, page_size=history.PAGE_SIZE, today=None, *, now=None, include_ids=False, cancelled=lambda:False):
        nonlocal cache_key,cache_value,checked
        key=(db,filters.scope)
        fresh=key!=cache_key or time.monotonic()-checked>=30
        result=history.query_page(db,filters,page,page_size,today,now=now,include_ids=include_ids,cancelled=cancelled,include_facets=fresh)
        if fresh:
            if cancelled(): raise history.QueryCancelled("Recherche annulée.")
            cache_value=result[-1]; cache_key=key; checked=time.monotonic()
            return result
        return (*result,cache_value)
    return query


def local_drive_path(path):
    import ntpath
    if not isinstance(path,str) or not path or path.startswith(('\\\\','//')): return False
    drive,tail=ntpath.splitdrive(path)
    return len(drive)==2 and drive[0].isascii() and drive[0].isalpha() and drive[1]==':' and tail.startswith(('\\','/'))
