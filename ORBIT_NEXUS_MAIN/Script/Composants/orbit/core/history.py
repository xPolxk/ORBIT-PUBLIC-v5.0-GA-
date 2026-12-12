"""Recherche, pagination et export des traces déjà collectées (aucun accès aux sources Windows)."""
import csv
import math
import ntpath
import os
import sqlite3
import tempfile
import time as clock
from datetime import datetime, date, time, timedelta
from pathlib import Path
from dataclasses import dataclass
from orbit.core.db import connection

PAGE_SIZE = 200
# Rare literal searches can retain a small set of matching IDs, avoiding a
# second expensive Unicode casefold scan. Common terms fall back to SQL paging.
RARE_MATCH_CAP = 4096
ARCHIVE_SECONDS = 2 * 60 * 60
SCOPE_RECENT = "recent"
SCOPE_ARCHIVE = "archive"
SCOPE_ALL = "all"
ROLLING_SCOPES = {f"last_{h}h": h * 3600 for h in (4, 6, 12, 24)}
UNKNOWN_DATE = 'Date inconnue / non fiable'
COLUMNS = 'target_path, event_time, source, display_name, category, reliability, note'
# Typical positive dates before 2100 have a fast SQL-only path. Exceptional
# future dates are checked with the same platform conversion used by the UI.
# CASE also handles malformed legacy rows (SQLite REAL affinity is not strict).
VALID_DATE_SQL = "(CASE WHEN event_time IS NULL OR typeof(event_time) NOT IN ('integer','real') OR event_time<=0 OR event_time>=253402300800 THEN 0 WHEN event_time<4102444800 THEN 1 ELSE orbit_date_valid(event_time) END)"


@dataclass(frozen=True)
class Filters:
    term: str = ''
    category: str = ''
    source: str = ''
    reliability: str = ''
    period: str = 'Tout'
    start: date | None = None
    end: date | None = None
    categories: tuple[str, ...] = ()
    scope: str = SCOPE_ALL
    application: str = ""


@dataclass(frozen=True)
class TimedFilters(Filters):
    """An exact, half-open time window shared by reads and every export."""
    start_time: float = 0
    end_time: float = 0


def bounds(filters, today):
    """Périodes calendaires locales inclusives, fin exclusive (y compris DST)."""
    if filters.period == "Aujourd'hui":
        start = end = today
    elif filters.period == 'Hier':
        start = end = today - timedelta(days=1)
    elif filters.period == '7 derniers jours':
        start, end = today - timedelta(days=6), today
    elif filters.period == '30 derniers jours':
        start, end = today - timedelta(days=29), today
    elif filters.period == 'Personnalisée':
        start, end = filters.start, filters.end
        if start is None or end is None or start > end:
            raise ValueError('La date de début doit précéder ou égaler la date de fin.')
    else:
        return None
    return (datetime.combine(start, time.min).timestamp(),
            datetime.combine(end + timedelta(days=1), time.min).timestamp())


def where(filters, today, now=None, *, fast_fields=False):
    clauses, values = [], []
    cutoff = (clock.time() if now is None else now) - ARCHIVE_SECONDS
    if filters.scope == SCOPE_RECENT:
        clauses.append(f"(event_time > 0 AND event_time > ? AND manual_archived = 0 AND {VALID_DATE_SQL}=1)")
        values.append(cutoff)
    elif filters.scope in ROLLING_SCOPES:
        as_of = clock.time() if now is None else now
        clauses.append(f"(event_time > ? AND event_time <= ? AND {VALID_DATE_SQL}=1)")
        values.extend((as_of - ROLLING_SCOPES[filters.scope], as_of))
    elif filters.scope == SCOPE_ARCHIVE:
        clauses.append(f"(event_time <= ? OR manual_archived = 1 OR {VALID_DATE_SQL}=0)")
        values.append(max(0, cutoff))
    elif filters.scope != SCOPE_ALL:
        raise ValueError("Périmètre inconnu.")
    for col, val in [('category', filters.category), ('source', filters.source), ('reliability', filters.reliability)]:
        if val and val != 'Tout':
            # Jump Lists historiques peuvent comporter un suffixe.
            if col == 'source' and val == 'Jump List':
                clauses.append('(source = ? OR substr(source,1,?) = ?)')
                values.extend((val, len(val), val))
            else:
                clauses.append(f'{col} = ?')
                values.append(val)
    if filters.application and filters.application != "Tout":
        clauses.append("orbit_application(source,category,target_path,display_name)=?")
        values.append(filters.application)
    if filters.categories:
        clauses.append('category IN (' + ','.join('?' for _ in filters.categories) + ')')
        values.extend(filters.categories)
    if filters.period == UNKNOWN_DATE:
        clauses.append(f'{VALID_DATE_SQL}=0')
    else:
        limits = bounds(filters, today)
        if limits:
            clauses.append(f'event_time > 0 AND event_time >= ? AND event_time < ? AND {VALID_DATE_SQL}=1')
            values.extend(limits)
    if isinstance(filters,TimedFilters):
        a,b=filters.start_time,filters.end_time
        if not all(type(v) in (int,float) and math.isfinite(v) for v in (a,b)) or not 0<a<b:
            raise ValueError('Plage horaire invalide.')
        clauses.append(f'event_time >= ? AND event_time < ? AND {VALID_DATE_SQL}=1')
        values.extend((a,b))
    term = filters.term.strip().casefold()
    if term:
        # La recherche reste littérale (%, _, apostrophes, espaces, Unicode).
        # A needle without ASCII spaces cannot cross field separators.
        # Short-circuit individual folded fields; preserve exact phrase search.
        columns = ('target_path', 'display_name', 'category', 'source', 'reliability', 'note')
        if fast_fields and ' ' not in term:
            args = ', '.join(f"COALESCE(CAST({col} AS TEXT),'')" for col in columns)
            clauses.append(f"contains_fold_fields({args}, ?) = 1")
        else:
            clauses.append("contains_fold(COALESCE(target_path,'') || ' ' || COALESCE(display_name,'') || ' ' || COALESCE(category,'') || ' ' || COALESCE(source,'') || ' ' || COALESCE(reliability,'') || ' ' || COALESCE(note,''), ?) = 1")
        values.append(term)
    return (' WHERE ' + ' AND '.join(clauses) if clauses else '', values)


def application_label(source, category, path, name):
    """Only applications explicitly attributable to the recorded source or executable."""
    from orbit.collectors import sources, details, live
    known={details.CHROME:'Google Chrome', details.EDGE:'Microsoft Edge',
           details.FIREFOX:'Mozilla Firefox', details.STEAM:'Steam', details.VLC:'VLC'}
    if source in known: return known[source]
    if category in (live.APP, live.APP_GONE, live.BROWSER, live.BROWSER_GONE, sources.CAT_APP):
        for value in (path,name):
            if isinstance(value,str):
                exe=ntpath.basename(value).casefold()
                if exe.endswith('.exe') and len(exe)<=256:
                    return {'chrome.exe':'Google Chrome','msedge.exe':'Microsoft Edge',
                            'firefox.exe':'Mozilla Firefox','steam.exe':'Steam','vlc.exe':'VLC',
                            'explorer.exe':'Explorateur Windows'}.get(exe,exe)
    if source==live.SOURCE and category in (live.FOLDER,live.FOLDER_GONE):
        return 'Explorateur Windows'
    return ''


def available_facets(con, filters, today, now):
    from orbit.collectors import sources, details, live
    clause,args=where(Filters(scope=filters.scope),today,now)
    pairs=con.execute('SELECT DISTINCT source,category FROM events'+clause,args).fetchall()
    clean=lambda values: tuple(sorted({v for v in values if isinstance(v,str) and v and v!='Tout'},key=lambda v:(v.casefold(),v)))
    apps={application_label(source,category,None,None) for source,category in pairs}
    # Browser history may have tens of thousands of distinct URL/title rows;
    # they are classified by source above, never by URL or private title.
    exec_categories=(live.APP,live.APP_GONE,live.BROWSER,live.BROWSER_GONE,sources.CAT_APP)
    suffix=' AND ' if clause else ' WHERE '
    sql=('SELECT DISTINCT source,category,target_path,display_name FROM events'+clause+suffix+
         'category IN ('+','.join('?' for _ in exec_categories)+')')
    apps.update(application_label(*r) for r in con.execute(sql,[*args,*exec_categories]))
    return clean(source for source,_ in pairs),clean(category for _,category in pairs),clean(apps)


def setup_search(con):
    # Same casefold and concatenation as before; return only a boolean,
    # rather than transferring the normalized text back through SQLite.
    # Ephemeral per-connection memo for repeated search text, bounded in both
    # entries and characters. No persistent index or data copied to disk.
    memo = {}; memo_chars = 0; last_needle = None
    attempts = hits = 0; enabled = True
    def contains_fold(value, needle):
        nonlocal memo_chars, last_needle, attempts, hits, enabled
        value = str(value or '')
        if needle != last_needle:
            memo.clear(); memo_chars = 0; last_needle = needle
            attempts = hits = 0; enabled = True
        if not enabled or len(value) > 1024:
            return int(needle in value.casefold())
        attempts += 1
        found = memo.get(value)
        if found is not None:
            hits += 1
            return found
        if attempts >= 32768 and hits * 20 < attempts:
            # High-cardinality data: avoid a costly memo with few hits.
            memo.clear(); enabled = False
            return int(needle in value.casefold())
        found = int(needle in value.casefold())
        if len(memo) < 16384 and memo_chars + len(value) <= 2 * 1024 * 1024:
            memo[value] = found; memo_chars += len(value)
        return found
    con.create_function('contains_fold', 2, contains_fold)
    con.create_function('contains_fold_fields', 7,
                        lambda a,b,c,d,e,f,n: int(n in a.casefold() or n in b.casefold()
                            or n in c.casefold() or n in d.casefold() or n in e.casefold() or n in f.casefold()))
    con.create_function('orbit_date_valid',1,lambda value:int(event_datetime(value) is not None))
    con.create_function('orbit_application',4,application_label,deterministic=True)


class QueryCancelled(RuntimeError):
    pass


def query_page(db_path, filters, page=0, page_size=PAGE_SIZE, today=None, *, now=None,
               include_ids=False, cancelled=lambda:False, include_facets=False):
    """One read-only snapshot; cancellable while SQLite runs a long search."""
    today = today or date.today()
    if page_size <= 0:
        raise ValueError('Taille de page invalide')
    if cancelled():
        raise QueryCancelled('Recherche annulée.')
    clause, params = where(filters, today, now)
    try:
        with connection(db_path, readonly=True, timeout=1) as con:
            setup_search(con)
            con.set_progress_handler(lambda: int(cancelled()), 1000)
            con.execute('BEGIN')
            total = con.execute('SELECT COUNT(*) FROM events').fetchone()[0]
            start, end = bounds(Filters(period="Aujourd'hui"), today)
            today_count = con.execute('SELECT COUNT(*) FROM events WHERE event_time>0 AND event_time>=? AND event_time<?', (start,end)).fetchone()[0]
            matched = None
            if filters.term.strip():
                # LIMIT before sort: SQLite can stop early for common terms.
                # IDs/timestamps only; never materialize all matching texts.
                probe = con.execute('WITH matches AS MATERIALIZED (SELECT id,event_time FROM events'
                    + clause + ' LIMIT ?) SELECT id FROM matches ORDER BY event_time DESC,id DESC',
                    [*params,RARE_MATCH_CAP+1]).fetchall()
                if len(probe) <= RARE_MATCH_CAP:
                    matched = [rid for (rid,) in probe]
                else:
                    # Only use short-circuit evaluation for a term already
                    # observed to be common. Rare and absent queries keep the
                    # original one-pass scan, including exact phrase matching.
                    clause, params = where(filters, today, now, fast_fields=True)
            count = len(matched) if matched is not None else (con.execute('SELECT COUNT(*) FROM events' + clause, params).fetchone()[0] if clause else total)
            page = max(0, min(page, max(0, (count-1)//page_size)))
            columns = COLUMNS + (', id' if include_ids else '')
            if matched is None and count == total:
                # Exact count in this snapshot: every row already matches.
                # Skip re-evaluating the predicate during page retrieval.
                clause, params = '', []
            if not count:
                rows = []  # Avoid scanning again for a known empty result.
            elif matched is not None:
                selected = matched[page*page_size:(page+1)*page_size]
                # Preserve the snapshot's canonical ordering while respecting
                # SQLite builds with a low bound-parameter limit (e.g. 999).
                rows = []
                cap = min(900, con.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER)) if hasattr(con, 'getlimit') else 900
                for offset in range(0, len(selected), cap):
                    if cancelled(): raise QueryCancelled('Recherche annulée.')
                    batch = selected[offset:offset+cap]
                    rows.extend(con.execute('SELECT ' + columns + ' FROM events WHERE id IN ('
                        + ','.join('?' for _ in batch) + ') ORDER BY event_time DESC,id DESC', batch).fetchall())
            elif page:
                # Count is exact and belongs to this snapshot. Read from the
                # nearest end; the final page can contain fewer than page_size
                # rows. Reverse BOTH keys, including the tie-break ID.
                start_index = page * page_size
                length = min(page_size, count - start_index)
                reverse_offset = count - start_index - length
                reverse = reverse_offset < start_index
                order = 'event_time ASC, id ASC' if reverse else 'event_time DESC, id DESC'
                offset = reverse_offset if reverse else start_index
                # Read only IDs until we reach the page; load full text only
                # for the chosen rows, restoring the canonical descending order.
                rows = con.execute('SELECT ' + columns + ' FROM events WHERE id IN ('
                    'SELECT id FROM events' + clause + ' ORDER BY ' + order + ' LIMIT ? OFFSET ?) '
                    'ORDER BY event_time DESC, id DESC', [*params,length,offset]).fetchall()
            else:
                rows = con.execute('SELECT ' + columns + ' FROM events' + clause + ' ORDER BY event_time DESC, id DESC LIMIT ? OFFSET ?', [*params,page_size,page*page_size]).fetchall()
            facets=available_facets(con,filters,today,now) if include_facets else None
        if cancelled():
            raise QueryCancelled('Recherche annulée.')
    except sqlite3.OperationalError:
        if cancelled():
            raise QueryCancelled('Recherche annulée.') from None
        raise
    result=(rows, count, page, total, today_count)
    return (*result,facets) if include_facets else result


def archive_recent(db_path, event_ids=None, *, now=None):
    """Marque les traces récentes, sans modifier les événements ni leurs dates.

    None = toutes les traces récentes, indépendamment des filtres ; une
    sélection vide ne fait rien. Les nouvelles traces restent non marquées.
    """
    cutoff = max(0, (clock.time() if now is None else now) - ARCHIVE_SECONDS)
    with connection(db_path,existing=True) as con:
        con.execute('BEGIN IMMEDIATE')
        setup_search(con)
        sql = f'UPDATE events SET manual_archived=1 WHERE manual_archived=0 AND event_time> ? AND {VALID_DATE_SQL}=1'
        if event_ids is None:
            return con.execute(sql, (cutoff,)).rowcount
        ids = tuple(dict.fromkeys(event_ids))
        return con.executemany(sql + ' AND id=?', ((cutoff, rid) for rid in ids)).rowcount


def restore_manual_archive(db_path, event_ids):
    """Retire uniquement le marquage manuel ; le délai automatique s'applique."""
    ids = tuple(dict.fromkeys(event_ids))
    with connection(db_path,existing=True) as con:
        con.execute('BEGIN IMMEDIATE')
        return con.executemany('UPDATE events SET manual_archived=0 WHERE manual_archived=1 AND id=?', ((rid,) for rid in ids)).rowcount


def event_datetime(stamp):
    try:
        return datetime.fromtimestamp(stamp) if type(stamp) in (int,float) and math.isfinite(stamp) and stamp > 0 else None
    except (ValueError, OverflowError, OSError, TypeError):
        return None


def csv_safe(value):
    """Neutralise les cellules textuelles interprétables comme formules par Excel."""
    text = str(value or '')
    return "'" + text if text.lstrip().startswith(('=', '+', '-', '@')) or text.startswith(('\t','\r','\n')) else text


class ExportCancelled(RuntimeError):
    pass


def checked_export_destination(db_path, destination, suffix):
    """Best-effort local destination guard, shared by all history exports.

    Never accept a redirected parent/target or an alias of the DB/sidecars.
    Recheck before publication; concurrent path replacement is not eliminated.
    """
    from orbit.collectors import sources
    destination=Path(destination).absolute()
    db_path=Path(db_path)
    if destination.suffix.lower()!=suffix:
        raise ValueError(f'Choisissez un fichier portant l’extension {suffix}.')
    if not db_path.is_file():
        raise FileNotFoundError('Base d’historique absente.')
    if not sources.local_non_redirected_path(destination.parent) or not sources.local_non_redirected_path(destination,missing_ok=True):
        raise ValueError('Choisissez une destination locale sans redirection.')
    for p in (db_path,*(Path(str(db_path)+s) for s in ('-wal','-shm','-journal'))):
        if destination.resolve()==p.resolve() or (destination.exists() and p.exists() and os.path.samefile(destination,p)):
            raise ValueError('Destination réservée à la base de données.')
    return destination


def export_filtered(db_path, destination, filters, today=None, *, now=None,
                    anonymize=False, cancelled=lambda:False, progress=lambda count:None, require_wal=False):
    if cancelled():
        raise ExportCancelled('Export annulé ; destination inchangée.')
    destination = checked_export_destination(db_path,destination,'.csv')
    clause, params = where(filters, today or date.today(), now)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', newline='', encoding='utf-8-sig', dir=destination.parent, prefix='.orbit-export-', suffix='.tmp', delete=False) as f:
            temp = Path(f.name)
            writer = csv.writer(f, delimiter=';')
            writer.writerow(['Date et heure', 'Élément', 'Chemin complet', 'Catégorie', 'Source', 'Fiabilité', 'Remarque'])
            count = 0
            with connection(db_path, readonly=True) as con:
                setup_search(con)
                con.set_progress_handler(lambda: int(cancelled()),1000)
                if require_wal:
                    # Start the read snapshot before checking mode; an external
                    # mode change must not silently turn this into a DELETE reader.
                    con.execute('BEGIN')
                    con.execute('SELECT count(*) FROM sqlite_master').fetchone()
                    if con.execute('PRAGMA journal_mode').fetchone()[0].lower()!='wal':
                        raise RuntimeError('Mode WAL indisponible ; relancez l’export.')
                for target, stamp, source, name, category, reliability, note in con.execute('SELECT ' + COLUMNS + ' FROM events' + clause + ' ORDER BY event_time DESC, id DESC', params):
                    dt = event_datetime(stamp)
                    if cancelled():
                        raise ExportCancelled('Export annulé ; destination inchangée.')
                    if anonymize:
                        target=name=note=''
                    writer.writerow([csv_safe(v) for v in (dt.isoformat(sep=' ', timespec='seconds') if dt else UNKNOWN_DATE, name or (Path(target).name if target else ''), target, category, source, reliability, note)])
                    count += 1
                    if count % 200 == 0:
                        progress(count)
            f.flush(); os.fsync(f.fileno())
        if cancelled():
            raise ExportCancelled('Export annulé ; destination inchangée.')
        checked_export_destination(db_path,destination,'.csv')
        if cancelled(): raise ExportCancelled('Export annulé ; destination inchangée.')
        os.replace(temp, destination)
        return count
    except Exception:
        if cancelled():
            raise ExportCancelled('Export annulé ; destination inchangée.') from None
        raise
    finally:
        if temp is not None and temp.exists():
            temp.unlink()
