"""EXPLORER beta: bounded day reconstruction and independent verified snapshots.

The live database remains schema 1. Snapshot projection is a versioned view,
not a copy of the events, so forgetting/deleting an event cannot leave a
second event row behind. No unknown timestamp or observation is fabricated.
"""
from collections import Counter
from datetime import date
from pathlib import Path
import json
import sqlite3

from orbit.core import analytics, explorer, history, storage
from orbit.core.atomic_file import atomic_text
from orbit.core.db import connection
from orbit.collectors import sources

VIEW = 'orbit_explorer_v1'
MAX_DAY_ROWS = 200
MAX_FAVORITES = 20


def _check_day(day):
    if type(day) is not date or day==date.max:
        raise ValueError('Jour invalide.')


def _day_snapshot(con, day, limit, cancelled):
    """Use the caller's single SQLite snapshot; bounded detail output."""
    start,end=analytics.day_bounds(day)
    groups=Counter(); events=[]; count=0
    # For ordinary dates the numeric, positive, day-bounded timestamp is
    # representable in UTC. Aggregate in SQLite rather than converting every
    # event into a Python datetime. Near the upper datetime limit retain the
    # original per-row verification (rounding / platform conversion).
    if end <= 253402300000:
        if cancelled(): raise history.QueryCancelled('Analyse annulée.')
        clause="event_time>0 AND event_time>=? AND event_time<? AND typeof(event_time) IN ('integer','real')"
        for src,category,n in con.execute('SELECT source,category,count(*) FROM events WHERE '+clause+' GROUP BY source COLLATE BINARY,category COLLATE BINARY',(start,end)):
            if cancelled(): raise history.QueryCancelled('Analyse annulée.')
            sid=explorer.source_id(src)
            cls,_,_=explorer._semantics(sid,category)
            groups[(sid,cls)]+=n; count+=n
        if limit:
            for rid,src,category,stamp in con.execute('SELECT id,source,category,event_time FROM events WHERE '+clause+' ORDER BY event_time DESC,id DESC LIMIT ?',(start,end,limit)):
                if cancelled(): raise history.QueryCancelled('Analyse annulée.')
                dt=explorer.utc_stamp(stamp)
                if dt is None: raise ValueError('Horodatage hors domaine qualifié.')
                sid=explorer.source_id(src); cls,kind,_=explorer._semantics(sid,category)
                events.append((rid,dt.isoformat(),sid,cls,kind))
    else:
        for rid,src,category,stamp in con.execute('SELECT id,source,category,event_time FROM events WHERE event_time>0 AND event_time>=? AND event_time<? ORDER BY event_time DESC,id DESC',(start,end)):
            if cancelled(): raise history.QueryCancelled('Analyse annulée.')
            sid=explorer.source_id(src)
            # Only dates inside this representable calendar day enter the query.
            # Keep the qualified date check even for corrupted legacy values.
            dt=explorer.utc_stamp(stamp)
            if dt is None: continue
            cls,kind,_=explorer._semantics(sid,category)
            groups[(sid,cls)]+=1
            count+=1
            if len(events)<limit:
                events.append((rid,dt.isoformat(),sid,cls,kind))
    usage=analytics.screen_time(con,day,'Jour',cancelled)
    return {'date':day.isoformat(),'records':count,'groups':dict(groups),'events':tuple(events),'limited':count>limit,
            'measured_seconds':usage['seconds'],'ambiguous_seconds':usage['ambiguous_seconds'],
            'hours':tuple(usage['bins']),'day_seconds':end-start,'continuous_coverage_known':False,
            'unmeasured_seconds':usage['unmeasured_seconds'],'gap_count':usage['gap_count'],
            'largest_gap_seconds':usage['largest_gap_seconds']}


def _unknown_dates(con):
    # The legacy sentinel is 0, but invalid numeric/text values also lack a
    # qualified date. Match explorer.utc_stamp rather than inventing dates.
    con.create_function('orbit_valid_date',1,lambda value:int(explorer.utc_stamp(value) is not None))
    return con.execute("SELECT count(*) FROM events WHERE event_time IS NULL OR typeof(event_time) NOT IN ('integer','real') OR event_time<=0 OR (event_time>=253402300799 AND NOT orbit_valid_date(event_time))").fetchone()[0]


def day_report(db, day, *, limit=MAX_DAY_ROWS, cancelled=lambda:False, archive=False):
    _check_day(day)
    if type(limit) is not int or not 1<=limit<=MAX_DAY_ROWS:
        raise ValueError('Limite invalide.')
    if cancelled(): raise history.QueryCancelled('Analyse annulée.')
    try:
        with connection(db,readonly=True,timeout=1) as con:
            con.set_progress_handler(lambda:int(cancelled()),1000)
            con.execute('PRAGMA trusted_schema=OFF')
            con.execute('BEGIN')
            if archive:
                if con.execute('PRAGMA user_version').fetchone()[0]!=storage.SCHEMA_VERSION:
                    raise ValueError('Version d’archive non reconnue.')
                verify_projection(con)
            result=_day_snapshot(con,day,limit,cancelled)
            result['archive']=bool(archive)
            result['unknown_dates_global']=_unknown_dates(con)
    except sqlite3.OperationalError:
        if cancelled(): raise history.QueryCancelled('Analyse annulée.') from None
        raise
    if cancelled(): raise history.QueryCancelled('Analyse annulée.')
    return result


def compare_days(db, first, second, *, cancelled=lambda:False):
    """Aggregate-only comparison, same read transaction, no inferred activity."""
    _check_day(first); _check_day(second)
    if first==second: raise ValueError('Choisissez deux journées distinctes.')
    if cancelled(): raise history.QueryCancelled('Analyse annulée.')
    try:
        with connection(db,readonly=True,timeout=1) as con:
            con.set_progress_handler(lambda:int(cancelled()),1000)
            con.execute('BEGIN')
            a=_day_snapshot(con,first,0,cancelled)
            b=_day_snapshot(con,second,0,cancelled)
            unknown=_unknown_dates(con)
    except sqlite3.OperationalError:
        if cancelled(): raise history.QueryCancelled('Analyse annulée.') from None
        raise
    if cancelled(): raise history.QueryCancelled('Analyse annulée.')
    for r in (a,b):
        del r['events'],r['limited']
    return {'first':a,'second':b,'unknown_dates_global':unknown,'continuous_coverage_known':False}


def comparison_text(report):
    a,b=report['first'],report['second']
    lines=['Comparaison de deux journées locales — même instantané SQLite.',
           'Les nombres de traces ne mesurent pas une durée ; les périodes sans mesure restent inconnues.',
           'Aucune conclusion sur une hausse ou baisse réelle d’activité. Journées entières, y compris les heures futures ; les durées calendaires peuvent différer.']
    for r in (a,b):
        lines.extend(('',f"{r['date']} — {r['records']} traces datées",f"Durée au premier plan mesurée : {analytics.duration(r['measured_seconds'])}",
                      f"Dont ambiguë : {analytics.duration(r['ambiguous_seconds'])} ; journée : {analytics.duration(r['day_seconds'])}",
                      f"Sans mesure : {analytics.duration(r['unmeasured_seconds'])} ({r['gap_count']} plages)."))
    lines.extend(('',f"{report['unknown_dates_global']} traces non datées dans la base entière, non attribuées.",'Source / classe de preuve : première journée → seconde journée'))
    for sid,cls in sorted(set(a['groups'])|set(b['groups'])):
        lines.append(f"{explorer.LABELS[sid]} · {cls} : {a['groups'].get((sid,cls),0)} → {b['groups'].get((sid,cls),0)}")
    return '\n'.join(lines)


def day_text(report):
    lines=[f"{report['date']} · {report['records']} traces datées · {analytics.duration(report['measured_seconds'])} au premier plan mesurées.",
           'Les périodes sans mesure restent inconnues, pas nécessairement inactives. Le calcul porte sur la journée entière (y compris les heures futures). Les traces ne prouvent pas une durée.',
           f"{report['unknown_dates_global']} traces sans date dans la base entière, non attribuées à ce jour.",
           'O : observé ; D : déclaré ; I : indice ; N : non qualifié. Dates ci-dessous en UTC.']
    if report.get('archive'): lines.insert(0,'ARCHIVE EN LECTURE SEULE — base active non modifiée.')
    for (sid,cls),n in sorted(report['groups'].items()):
        lines.append(f'{explorer.LABELS[sid]} · {cls} : {n}')
    lines.append(f"Durées ambiguës (applications simultanées) : {analytics.duration(report['ambiguous_seconds'])}.")
    lines.append(f"Sans mesure : {analytics.duration(report['unmeasured_seconds'])} · {report['gap_count']} plages · plus longue : {analytics.duration(report['largest_gap_seconds'])}.")
    lines.append('Durées mesurées par tranche horaire locale :')
    lines.extend(f'{hour} · {analytics.duration(seconds)}' if seconds else f'{hour} · aucune mesure' for hour,seconds in report['hours'])
    if report['limited']: lines.append('Liste limitée aux 200 dernières traces au maximum ; les compteurs couvrent toute la journée.')
    for rid,stamp,sid,cls,kind in report['events']:
        lines.append(f'#{rid} · {stamp or "—"} · {explorer.LABELS[sid]} · {cls} · {kind}')
    return '\n'.join(lines)


def _literal(value):
    return "'"+value.replace("'","''")+"'"


def projection_sql():
    """Versioned SQL view on a copy, one row per legacy ID, no duplicated PII.
    Raw legacy timestamp remains available, independently of qualified date.
    """
    from orbit.collectors import live, details
    entries=((live.SOURCE,'live'),(sources.SRC_RECENT_LNK,'recent_lnk'),
             (sources.SRC_RECENTDOCS,'recent_docs'),(details.CHROME,'chrome'),(details.EDGE,'edge'),(details.FIREFOX,'firefox'),
             (details.STEAM,'steam'),(details.VLC,'vlc'),(details.SYSTEM,'system'))
    sid='CASE WHEN substr(source,1,'+str(len(sources.SRC_JUMPLIST))+')='+_literal(sources.SRC_JUMPLIST)+" THEN 'jump_list' "
    sid+=' '.join('WHEN source='+_literal(src)+' THEN '+_literal(key) for src,key in entries)+" ELSE 'other' END"
    # Restrict to dates representable by Python/SQLite. Actual interpretation is
    # still source-specific and exact UTC conversion is available in explorer.explain.
    valid="typeof(event_time) IN ('integer','real') AND event_time>0 AND event_time<253402300800"
    # Generate the same source/category classification used by the inspector.
    semantic=[]
    for key in ('live','chrome','edge','firefox','steam','system','recent_lnk','recent_docs','jump_list','vlc'):
        categories=tuple(dict.fromkeys((live.APP,live.BROWSER,live.FOLDER,*live.GONE.values(),details.CAT_WEB,details.CAT_GAME,details.CAT_SYSTEM))) if key in ('live','chrome','edge','firefox','steam','system') else (None,)
        for cat in categories:
            cls,kind,_=explorer._semantics(key,cat)
            if cls=='N': continue
            condition=f"({sid})="+_literal(key)
            if cat is not None: condition+=' AND category='+_literal(cat)
            semantic.append((condition,cls,kind))
    cls_sql="CASE WHEN NOT ("+valid+") THEN 'N' "+' '.join('WHEN '+cond+' THEN '+_literal(cls) for cond,cls,_ in semantic)+" ELSE 'N' END"
    kind_sql="CASE WHEN NOT ("+valid+") THEN 'date_inconnue' "+' '.join('WHEN '+cond+' THEN '+_literal(kind) for cond,_,kind in semantic)+" ELSE 'non_qualifie' END"
    return f'''CREATE VIEW {VIEW} AS SELECT id AS legacy_id, {sid} AS source_id,
        CASE WHEN {valid} THEN event_time ELSE NULL END AS timestamp_epoch,
        event_time AS legacy_timestamp, category AS legacy_category,
        {cls_sql} AS evidence_class, {kind_sql} AS timestamp_kind,
        manual_archived, NULL AS observed_at, NULL AS imported_at,
        NULL AS machine_id, NULL AS volume_id, NULL AS privacy_revision
        FROM events'''


def install_projection(con):
    con.execute(f'DROP VIEW IF EXISTS {VIEW}')
    con.execute(projection_sql())


def verify_projection(con):
    # Reject unexpected definitions before evaluating an archive view.
    definition=con.execute("SELECT type,sql FROM sqlite_master WHERE name=?",(VIEW,)).fetchone()
    if definition!=('view',projection_sql()):
        raise RuntimeError('Définition de projection non reconnue.')
    for name in ('events','usage_spans'):
        if con.execute("SELECT type FROM sqlite_master WHERE name=?",(name,)).fetchone()!=('table',):
            raise RuntimeError('Table d’archive non reconnue.')
    count=con.execute('SELECT count(*) FROM events').fetchone()[0]
    projected=con.execute(f'SELECT count(*) FROM {VIEW}').fetchone()[0]
    different=con.execute(f'''SELECT count(*) FROM events e LEFT JOIN {VIEW} v ON v.legacy_id=e.id
        WHERE v.legacy_id IS NULL OR v.legacy_timestamp IS NOT e.event_time
        OR v.legacy_category IS NOT e.category OR v.manual_archived IS NOT e.manual_archived''').fetchone()[0]
    if count!=projected or different or con.execute('PRAGMA quick_check').fetchall()!=[('ok',)]:
        raise RuntimeError('Projection ou intégrité invalide.')
    return count


def create_snapshot(db,destination):
    """Explicit independent SQLite archive; never switch live path. No overwrite."""
    destination=Path(destination).absolute()
    if not sources.local_non_redirected_path(destination.parent) or not sources.local_non_redirected_path(destination,missing_ok=True):
        raise ValueError('Destination locale non redirigée requise.')
    output=storage.backup_to(destination,source=db)
    with connection(output,existing=True) as con:
        con.execute('BEGIN IMMEDIATE')
        install_projection(con)
        count=verify_projection(con)
        spans=con.execute('SELECT count(*) FROM usage_spans').fetchone()[0]
    return count,spans


def load_favorites(path):
    path=Path(path)
    if not path.exists(): return []
    if not sources.local_non_redirected_path(path) or path.stat().st_size>100_000:
        raise ValueError('Fichier de recherches invalide.')
    value=json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(value,list) or len(value)>MAX_FAVORITES or any(not isinstance(s,str) or not 0<len(s)<=512 or '\x00' in s for s in value) or len(set(value))!=len(value):
        raise ValueError('Recherches enregistrées invalides.')
    return value


def save_favorite(path,term,*,remove=False):
    if not isinstance(term,str) or not 0<len(term.strip())<=512 or '\x00' in term:
        raise ValueError('Recherche vide ou trop longue.')
    term=term.strip(); path=Path(path)
    if not sources.local_non_redirected_path(path.parent) or not sources.local_non_redirected_path(path,missing_ok=True):
        raise ValueError('Stockage local non redirigé requis.')
    old=load_favorites(path)
    if remove: new=[s for s in old if s!=term]
    elif term in old: return old
    else: new=old+[term]
    if len(new)>MAX_FAVORITES: raise ValueError('Limite de 20 recherches.')
    atomic_text(path,json.dumps(new,ensure_ascii=False))
    return new
