"""Conservative path interpretation of stored traces, without filesystem reads.

A literal recorded path is not a file identity, and a process path is not a
media path. Never join traces on basename or temporal proximity here.
"""
import ntpath
import re
import sqlite3
import time
from orbit.core.db import connection
from orbit.core import history
from orbit.collectors import sources, live, details

PREVIEW_BUDGET_S = 3.0

def _bounded_rows(con, sql, params, *, deadline=None):
    """Cooperative SQL deadline; never report an interrupted search as empty."""
    if deadline is None:
        deadline=time.monotonic()+PREVIEW_BUDGET_S
    if time.monotonic()>=deadline:
        raise TimeoutError("Délai de recherche dépassé ; résultat non établi.")
    con.set_progress_handler(lambda:int(time.monotonic()>=deadline),1000)
    try:
        return con.execute(sql,params).fetchall()
    except sqlite3.OperationalError as exc:
        if getattr(exc,"sqlite_errorcode",None)==sqlite3.SQLITE_INTERRUPT:
            raise TimeoutError("Délai de recherche dépassé ; résultat non établi.") from None
        raise
    finally:
        con.set_progress_handler(None,0)


def recorded_drive(path):
    """Drive letter as recorded, not a physical volume ID."""
    if not isinstance(path, str) or not path or any(ord(c)<32 for c in path):
        return ''
    candidate=path.replace('/', '\\')
    if candidate.startswith('\\\\?\\'):
        candidate=candidate[4:]
    drive,tail=ntpath.splitdrive(candidate)
    return drive.upper() if re.fullmatch(r'[A-Za-z]:',drive) and tail.startswith('\\') else ''


def path_role(path, source, category):
    if not path:
        return 'Chemin non fourni par la source.'
    if category==details.CAT_DOWNLOAD:
        return "Adresse d’origine du téléchargement ; chemin local dans la remarque, fichier non vérifié."
    if category==details.CAT_WEB:
        return 'Adresse web enregistrée ; pas un chemin de fichier.'
    if source==live.SOURCE and category in (live.APP,live.BROWSER,live.APP_GONE,live.BROWSER_GONE):
        return 'Exécutable du processus observé. Fichier utilisé non identifié.'
    if source==live.SOURCE and category in (live.FOLDER,live.FOLDER_GONE):
        return 'Dossier observé ; aucun fichier enfant déduit.'
    if source==details.VLC and category==details.CAT_MEDIA:
        return 'Média référencé par VLC ; lecture et date non confirmées.'
    if category==sources.CAT_APP:
        return 'Exécutable référencé ; lancement non confirmé.'
    if category==sources.CAT_FOLDER:
        return 'Dossier référencé ; ouverture non confirmée.'
    if category in (sources.CAT_FILE_OPENED,sources.CAT_MODIFIED,sources.CAT_REFERENCE):
        return 'Cible enregistrée par la source ; voir sa provenance.'
    return 'Valeur enregistrée ; nature de la cible non établie.'


def display_target(path):
    """Display the stored value verbatim, not a derived parent directory."""
    return path or '—'


def can_investigate(path, category):
    return bool(category!=details.CAT_WEB and recorded_drive(path))


def is_vlc_process(path, source, category):
    return (source==live.SOURCE and category in (live.APP,live.APP_GONE)
            and isinstance(path,str) and ntpath.basename(path).casefold()=='vlc.exe')


def recorded_rows(db, *, path=None, vlc=False, limit=100):
    """Read exact stored path or VLC references. No file identity or date inference.

    Limit applies to rows, not coverage. Preserve unknown dates and cross-drive
    distinctions; intentionally do not merge spelling/case/alias variants.
    """
    if type(limit) is not int or not 1<=limit<=200:
        raise ValueError('Limite invalide.')
    if vlc is True and path is None:
        clause='source=? AND category=?'; params=(details.VLC,details.CAT_MEDIA)
    elif vlc is False and recorded_drive(path):
        clause='target_path COLLATE BINARY = ? AND category IS NOT ?'; params=(path,details.CAT_WEB)
    else:
        raise ValueError('Chemin ou source non qualifiés.')
    with connection(db,readonly=True,timeout=1) as con:
        rows=_bounded_rows(con,'SELECT '+history.COLUMNS+' FROM events WHERE '+clause+' ORDER BY event_time DESC,id DESC LIMIT ?',(*params,limit+1))
    return rows[:limit],len(rows)>limit


def basename_rows(db, path, *, limit=100):
    """Find exact recorded filename on other paths, never infer same file.

    Compare case-sensitive spelling only. SQL suffix match followed by strict
    ordinary local-path validation; limit and deadline bound the preview.
    """
    from orbit.core.volume_probe import probe_path
    candidate=probe_path(path)
    if candidate is None or not ntpath.basename(candidate): raise ValueError('Nom non qualifié.')
    if type(limit) is not int or not 1<=limit<=200: raise ValueError('Limite invalide.')
    name=ntpath.basename(candidate)
    with connection(db,readonly=True,timeout=1) as con:
        # Validate before LIMIT; no network/file access.
        con.create_function('orbit_local_filename',1,lambda value:ntpath.basename(p) if (p:=probe_path(value)) else None)
        rows=_bounded_rows(con,'SELECT '+history.COLUMNS+' FROM events WHERE substr(target_path,-?) COLLATE BINARY=? AND orbit_local_filename(target_path) COLLATE BINARY=? AND target_path COLLATE BINARY<>? AND category IS NOT ? ORDER BY event_time DESC,id DESC LIMIT ?', (len(name),name,name,path,details.CAT_WEB,limit+1))
    return rows[:limit],len(rows)>limit


def path_history_summary(db, path, *, limit=100):
    """One read snapshot: exact path totals, qualified dates, source groups and preview.

    All dates retain source-dependent semantics. No alias, volume identity or
    filesystem lookup. A cooperative deadline covers all SQL operations.
    """
    from orbit.core import explorer
    if not recorded_drive(path):
        raise ValueError('Chemin non qualifié.')
    if type(limit) is not int or not 1<=limit<=200:
        raise ValueError('Limite invalide.')
    clause='target_path COLLATE BINARY = ? AND category IS NOT ?'
    params=(path,details.CAT_WEB)
    with connection(db,readonly=True,timeout=1) as con:
        con.execute('BEGIN')
        deadline=time.monotonic()+PREVIEW_BUDGET_S
        # SQL aggregate memory is bounded by the fixed source vocabulary.
        con.create_function('orbit_source_id',1,explorer.source_id)
        con.create_function('orbit_qualified_stamp',1,lambda value: value if explorer.utc_stamp(value) is not None else None)
        groups=_bounded_rows(con,
            'SELECT orbit_source_id(source),count(*),count(stamp),min(stamp),max(stamp) '
            'FROM (SELECT source,orbit_qualified_stamp(event_time) AS stamp FROM events WHERE '+clause+') '
            'GROUP BY orbit_source_id(source)',params,deadline=deadline)
        total=sum(group[1] for group in groups)
        dated=sum(group[2] for group in groups)
        rows=[]
        if dated:
            # For sparse matches a time-index walk can perform a million random
            # row lookups to find 100 records. A small explicit sort avoids that
            # plan while still permitting a future index on the exact path.
            order='+event_time' if dated<=5000 else 'event_time'
            rows=_bounded_rows(con,'SELECT '+history.COLUMNS+' FROM events WHERE '+clause+
                ' AND orbit_qualified_stamp(event_time) IS NOT NULL ORDER BY '+order+' DESC,id DESC LIMIT ?',
                (*params,min(limit,dated)),deadline=deadline)
        if len(rows)<limit and total>dated:
            # Unknown dates are displayed last, not as artificially recent traces.
            rows+=_bounded_rows(con,'SELECT '+history.COLUMNS+' FROM events WHERE '+clause+
                ' AND orbit_qualified_stamp(event_time) IS NULL ORDER BY id DESC LIMIT ?',
                (*params,limit-len(rows)),deadline=deadline)
    return {'total':total,'dated':dated,'unknown':total-dated,
            'sources':tuple(sorted(groups)), 'rows':rows,'limited':total>limit}
