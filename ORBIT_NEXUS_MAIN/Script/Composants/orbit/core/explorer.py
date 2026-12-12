"""EXPLORER transition: read-only projection of legacy events and safe aggregate export.

No new source, physical migration, or retroactive inference. Legacy dates have
source-dependent meaning. An observed date range is not continuous coverage.
"""
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
import json
import math
import os
import sqlite3
import tempfile

from orbit.core import history
from orbit.core.db import connection
from orbit.collectors import sources, live, details

FORMAT = 'orbit.explorer.aggregate.v1'
LABELS = {'live':'Observation locale', 'recent_lnk':'Raccourcis récents',
          'recent_docs':'RecentDocs', 'jump_list':'Jump Lists', 'chrome':'Chrome',
          'edge':'Edge', 'firefox':'Firefox', 'steam':'Steam', 'vlc':'VLC', 'system':'Journal System', 'other':'Autre source / non qualifiée'}

_SOURCE_IDS = {live.SOURCE:'live',sources.SRC_RECENT_LNK:'recent_lnk',
            sources.SRC_RECENTDOCS:'recent_docs',details.CHROME:'chrome',details.EDGE:'edge',details.FIREFOX:'firefox',
            details.STEAM:'steam',details.VLC:'vlc',details.SYSTEM:'system'}

@dataclass(frozen=True)
class Evidence:
    source_id: str
    evidence_class: str
    timestamp_kind: str
    timestamp_utc: str | None
    explanation: str


def utc_stamp(value):
    if type(value) not in (int,float) or not math.isfinite(value) or value <= 0:
        return None
    try:
        return datetime.fromtimestamp(value, timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


def source_id(source):
    # Never export arbitrary source suffixes, even if a legacy database has them.
    if isinstance(source,str) and source.startswith(sources.SRC_JUMPLIST):
        return 'jump_list'
    return _SOURCE_IDS.get(source,'other') if isinstance(source,str) else 'other'


def _semantics(sid, category):
    if sid=='live' and category in (live.APP, live.BROWSER, live.FOLDER):
        return 'O','observation','Fenêtre ou dossier observé, pas preuve de présence humaine ni d’ouverture initiale.'
    if sid=='live' and category in live.GONE.values():
        return 'O','observation_absence','Fenêtre non retrouvée à cet instant ; pas une heure de fermeture certaine.'
    if sid=='system' and category==details.CAT_SYSTEM:
        return 'D','journalisation_systeme','Signal déclaré par le journal System ; date de journalisation, ni cause ni durée certaine.'
    if sid in ('chrome','edge','firefox') and category==details.CAT_WEB:
        return 'D','visite_declaree',f'Visite déclarée par {LABELS[sid]} ; pas une durée de lecture ni une présence sur ce PC certaine.'
    if sid=='chrome' and category==details.CAT_DOWNLOAD:
        return 'D','telechargement_declare', 'Téléchargement déclaré par Chrome ; état enregistré, fichier non vérifié.'
    if sid=='steam' and category==details.CAT_GAME:
        return 'D','derniere_activite_declaree','Dernière activité déclarée par Steam ; pas un historique exhaustif des lancements.'
    if sid=='recent_lnk':
        return 'I','metadonnee_raccourci','Métadonnée du raccourci récent ; ne prouve pas l’ouverture de la cible.'
    if sid in ('recent_docs','jump_list','vlc'):
        return 'I','reference_indirecte','Référence indirecte ; date individuelle et ouverture non garanties.'
    return 'N','non_qualifie','Sémantique de la source non qualifiée ; aucune action déduite.'


def describe_source(source, category):
    return _semantics(source_id(source),category)[2]


def explain(source, category, stamp):
    sid=source_id(source)
    cls,kind,reason=_semantics(sid,category)
    dt=utc_stamp(stamp)
    if dt is None:
        cls,kind='N','date_inconnue'
        reason='Date individuelle inconnue. '+reason
    return Evidence(sid,cls,kind,dt.isoformat() if dt else None,reason)


def coverage(db, filters, today=None, *, now=None, cancelled=lambda:False, progress=lambda count:None, require_wal=False):
    """Single snapshot of selected legacy records, fixed-memory source aggregates.

    No paths, notes, names, IDs, filter text, raw source names or event bodies
    leave this function. Dates are extrema of dated records, not coverage proof.
    """
    if cancelled(): raise history.ExportCancelled('Analyse annulée.')
    clause,params=history.where(filters,today or date.today(),now)
    groups={}; count=0
    try:
        with connection(db,readonly=True,timeout=1) as con:
            history.setup_search(con)
            con.set_progress_handler(lambda:int(cancelled()),1000)
            con.execute('BEGIN')
            if require_wal:
                con.execute('SELECT count(*) FROM sqlite_master').fetchone()
                if con.execute('PRAGMA journal_mode').fetchone()[0].lower()!='wal':
                    raise RuntimeError('Mode WAL indisponible ; relancez l’opération.')
            for source,category,stamp in con.execute('SELECT source,category,event_time FROM events'+clause,params):
                if cancelled(): raise history.ExportCancelled('Analyse annulée.')
                sid=source_id(source); dt=utc_stamp(stamp)
                cls=_semantics(sid,category)[0] if dt is not None else 'N'
                row=groups.get(sid)
                if row is None:
                    row=groups[sid]={'source_id':sid,'records':0,'dated':0,'undated':0,
                        'evidence':dict.fromkeys(('O','D','I','N'),0),'first_utc':None,'last_utc':None}
                row['records']+=1; row['evidence'][cls]+=1
                if dt is None: row['undated']+=1
                else:
                    row['dated']+=1
                    # Compare actual UTC instants (ISO text has optional fractions).
                    if row['first_utc'] is None or dt<row['first_utc']: row['first_utc']=dt
                    if row['last_utc'] is None or dt>row['last_utc']: row['last_utc']=dt
                count+=1
                if count%200==0: progress(count)
    except sqlite3.OperationalError:
        if cancelled(): raise history.ExportCancelled('Analyse annulée.') from None
        raise
    if cancelled(): raise history.ExportCancelled('Analyse annulée.')
    for row in groups.values():
        for key in ('first_utc','last_utc'):
            if row[key] is not None: row[key]=row[key].isoformat()
    return {'format':FORMAT,'records':count,'dated':sum(r['dated'] for r in groups.values()),
        'undated':sum(r['undated'] for r in groups.values()),'sources':[groups[k] for k in sorted(groups)],
        'continuous_coverage_known':False}


def coverage_text(report):
    lines=[f"{report['records']} traces sélectionnées · {report['dated']} datées · {report['undated']} sans date.",
           'Ces bornes indiquent les dates présentes, pas une observation continue ni un historique exhaustif.',
           'O : observé ; D : déclaré ; I : indice ; N : non qualifié ou date inconnue.']
    for row in report['sources']:
        first=(row['first_utc'] or '—')[:10]; last=(row['last_utc'] or '—')[:10]
        classes=' · '.join(f'{k} {v}' for k,v in row['evidence'].items() if v)
        lines.append(f"{LABELS[row['source_id']]} : {row['records']} · {row['dated']} datées · {first} → {last} (UTC) · {classes}")
    return '\n\n'.join(lines)


def export_aggregate(db, destination, filters, today=None, *, now=None, cancelled=lambda:False, progress=lambda count:None, require_wal=False):
    """Export only aggregate counts; no dates, individual events or search terms.

    Existing destination remains unchanged on cancellation or ordinary failure.
    Counts themselves may be sensitive; user explicitly chooses this export.
    """
    destination=history.checked_export_destination(db,destination,'.json')
    report=coverage(db,filters,today,now=now,cancelled=cancelled,progress=progress,require_wal=require_wal)
    for row in report['sources']:
        del row['first_utc'],row['last_utc']
    temp=None
    try:
        with tempfile.NamedTemporaryFile('w',encoding='utf-8',dir=destination.parent,prefix='.orbit-export-',suffix='.tmp',delete=False) as f:
            temp=Path(f.name); json.dump(report,f,ensure_ascii=False,indent=2,allow_nan=False); f.write('\n'); f.flush(); os.fsync(f.fileno())
        if cancelled(): raise history.ExportCancelled('Export annulé ; destination inchangée.')
        history.checked_export_destination(db,destination,'.json')
        if cancelled(): raise history.ExportCancelled('Export annulé ; destination inchangée.')
        os.replace(temp,destination)
        return report['records']
    finally:
        if temp is not None and temp.exists(): temp.unlink()
