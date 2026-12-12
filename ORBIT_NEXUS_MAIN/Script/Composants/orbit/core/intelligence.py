"""Local, bounded investigation of existing traces. No new collection or identity inference."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import json
import re
import sqlite3
import time
import unicodedata
from urllib.parse import urlsplit

from orbit.collectors import sources, live, details, system_preview
from orbit.core import analytics, explorer, history, volume_probe, correlation
from orbit.core.db import connection
from orbit.core.atomic_file import atomic_text
from orbit.core.privacy import Rules

MAX_ROWS = 10000
MAX_NODES = 30
CONTEXT_SECONDS = 15 * 60
MAX_GROUPS = 30
BUDGET = 5.0
CATEGORIES = {
    'tout': None,
    'fichiers': (sources.CAT_FILE_OPENED, sources.CAT_MODIFIED, sources.CAT_REFERENCE, details.CAT_DOWNLOAD),
    'dossiers': (sources.CAT_FOLDER, live.FOLDER, live.FOLDER_GONE),
    'logiciels': (sources.CAT_APP, live.APP, live.APP_GONE, live.BROWSER, live.BROWSER_GONE),
    'web': (details.CAT_WEB, details.CAT_DOWNLOAD, live.BROWSER, live.BROWSER_GONE),
    'jeux': (details.CAT_GAME,), 'medias': (details.CAT_MEDIA,), 'systeme': (details.CAT_SYSTEM,),
}
ALIASES = {'applications':'logiciels', 'videos':'medias', 'internet':'web', 'steam':'jeux', 'vlc':'medias', 'system':'systeme', 'traces':'tout'}
MONTHS = 'janvier fevrier mars avril mai juin juillet aout septembre octobre novembre decembre'.split()
MIN_DATE = date(1971, 1, 1)
# Source identity supplements the stored path/name for imported records.
SOURCE_APPS = {details.CHROME: "chrome.exe", details.EDGE: "msedge.exe",
               details.FIREFOX: "firefox.exe", details.STEAM: "steam.exe", details.VLC: "vlc.exe"}
BROWSER_IDS = frozenset(("chrome", "edge", "firefox"))

@dataclass(frozen=True)
class Request:
    category: str
    first: date
    last: date
    source: str | None = None


def _validate(req):
    if (type(req) is not Request or not isinstance(req.category,str) or req.category not in CATEGORIES
            or (req.source is not None and (not isinstance(req.source,str) or req.source not in explorer.LABELS)) or type(req.first) is not date or type(req.last) is not date
            or not MIN_DATE <= req.first <= req.last <= date(2099,12,31) or (req.last-req.first).days >= 366):
        raise ValueError('Période ou catégorie non prise en charge (1971–2099, 366 jours maximum).')
    return req


def parse(text, today=None):
    """Strict grammar; unknown tokens are rejected, never silently dropped."""
    today = date.today() if today is None else today
    if not isinstance(text,str) or len(text)>160 or type(today) is not date:
        raise ValueError('Requête non prise en charge.')
    text = ''.join(c for c in unicodedata.normalize('NFD',text.casefold()) if unicodedata.category(c)!='Mn')
    text = ' '.join(text.replace('’', "'").strip().rstrip('?!., ').split())
    match = re.fullmatch(r'(?:quels? |quelles? )?([a-z]+)(?: en| du| le| des)? (.+)', text)
    if not match: raise ValueError('Exemple : fichiers hier, jeux en octobre 2026, tout 7 jours.')
    cat, period = match.groups(); cat=ALIASES.get(cat,cat)
    if cat not in CATEGORIES: raise ValueError('Catégorie non reconnue.')
    # Optional source constraint is explicit and uses only known source IDs.
    source = None
    if ' source ' in period:
        period, source = period.rsplit(' source ', 1)
        if source not in explorer.LABELS:
            raise ValueError('Source non reconnue (ex. chrome, steam, live).')
    try:
        if period in ("aujourd'hui", 'hier'):
            first=last=today-timedelta(days=int(period=='hier'))
        elif m:=re.fullmatch(r'(\d{1,3}) jours',period):
            n=int(m[1]); first=today-timedelta(days=n-1); last=today
        elif m:=re.fullmatch(r'(\d{4}-\d{2}-\d{2})(?: au (\d{4}-\d{2}-\d{2}))?',period):
            first=date.fromisoformat(m[1]); last=date.fromisoformat(m[2] or m[1])
        elif m:=re.fullmatch(r'([a-z]+) (\d{4})',period):
            month=MONTHS.index(m[1])+1; year=int(m[2]); first=date(year,month,1)
            last=date(year+(month==12),month%12+1,1)-timedelta(days=1)
        elif re.fullmatch(r'\d{4}',period):
            year=int(period); first=date(year,1,1); last=date(year,12,31)
        else: raise ValueError('Période non reconnue.')
        return _validate(Request(cat,first,last,source))
    except (ValueError,OverflowError):
        raise ValueError('Période non reconnue ou hors limites.') from None


def _read(con, req, rules, limit, check):
    start=analytics.day_bounds(req.first)[0]; end=analytics.day_bounds(req.last)[1]
    cats=CATEGORIES[req.category]
    clause="event_time>0 AND event_time>=? AND event_time<? AND typeof(event_time) IN ('integer','real')"
    args=[start,end]
    if cats:
        clause+=' AND category IN ('+','.join('?' for _ in cats)+')'; args.extend(cats)
    # Privacy rules are evaluated before LIMIT. No path is resolved or opened.
    def allowed(src,path,name):
        if req.source is not None and explorer.source_id(src)!=req.source:
            return 0
        return int(SOURCE_APPS.get(src) not in rules.apps and not rules.excludes(path,name))
    if req.source is not None or rules.apps or rules.folders:
        con.create_function('orbit_allowed',3,allowed)
        clause+=' AND orbit_allowed(source,target_path,display_name)=1' 
    rows=con.execute('SELECT id,event_time,source,category,target_path,display_name FROM events WHERE '+clause+' ORDER BY event_time DESC,id DESC LIMIT ?',(*args,limit+1)).fetchall()
    check()
    return rows[:limit],len(rows)>limit


def _summarize(rows, limited, check, *, graph=True):
    by_source=Counter(); by_day=Counter(); classes=Counter(); kinds=Counter(); paths=defaultdict(list); entities=defaultdict(list); signals=[]; timeline=[]; groups=[]; last_stamp=None; group_count=0; signal_context=[]
    associations=correlation.Associations()
    for i,(rid,stamp,src,category,path,name) in enumerate(rows):
        if i%100==0: check()
        dt=history.event_datetime(stamp)
        if dt is None: raise ValueError('Horodatage hors domaine.')
        day=dt.date().isoformat()
        sid=explorer.source_id(src)
        # Aggregate exports do not need a UTC string or Evidence allocation
        # beyond their bounded timeline/system examples. Keep date validation
        # and the full evidence object for all graph/correlation rows.
        if graph or len(timeline)<30 or (sid=='system' and category==details.CAT_SYSTEM and len(signals)<30):
            ev=explorer.explain(src,category,stamp)
            cls,kind=ev.evidence_class,ev.timestamp_kind
        else:
            ev=None
            cls,kind,_=explorer._semantics(sid,category)
        by_source[sid]+=1; by_day[day]+=1; classes[cls]+=1; kinds[kind]+=1
        if len(timeline)<30: timeline.append((rid,ev.timestamp_utc,sid,cls,kind))
        if graph:
            associations.observe(rid,stamp,ev)
            if last_stamp is None or last_stamp-stamp>CONTEXT_SECONDS:
                group_count+=1
                if len(groups)<MAX_GROUPS:
                    groups.append({'newest_utc':ev.timestamp_utc,'oldest_utc':ev.timestamp_utc,'count':0,'ids':[]})
            if group_count<=MAX_GROUPS:
                g=groups[-1]; g['count']+=1; g['oldest_utc']=ev.timestamp_utc
                if len(g['ids'])<5: g['ids'].append(rid)
            last_stamp=stamp
        if graph and ev.source_id not in BROWSER_IDS and category!=details.CAT_WEB and isinstance(path,str) and len(path)<=1024 and volume_probe.probe_path(path):
            # Keep role in key: a recorded executable path and a file reference
            # cannot establish the target used by that executable.
            role='processus' if src==live.SOURCE and category in (live.APP,live.APP_GONE,live.BROWSER,live.BROWSER_GONE) else 'dossier' if category in (sources.CAT_FOLDER,live.FOLDER,live.FOLDER_GONE) else 'reference'
            paths[(path,role)].append((rid,ev.source_id,day))
        if graph and ev.source_id in BROWSER_IDS and category==details.CAT_WEB:
            origin=details.safe_url(path)
            if origin:
                host=urlsplit(origin).hostname
                if host and len(host)<=253:
                    entities[('domaine',host)].append((rid,ev.source_id,day))
        elif graph and ev.source_id=='steam' and category==details.CAT_GAME:
            if isinstance(name,str) and 0<len(name)<=160 and name.strip()==name and name.isprintable():
                entities[('jeu',name)].append((rid,ev.source_id,day))
        if sid=='system' and category==details.CAT_SYSTEM and len(signals)<30:
            label=name if isinstance(name,str) and name in system_preview.LABELS.values() else 'Signal système non précisé'
            signals.append((rid,ev.timestamp_utc,label))
            if graph:
                # Rows are descending by stamp/ID. Find closest neighbours
                # on each side within the SAME selected sample, never outside it.
                neighbours=[]
                for j in (i-1,i+1):
                    if 0<=j<len(rows) and abs(rows[j][1]-stamp)<=CONTEXT_SECONDS:
                        other=rows[j]
                        evidence=explorer.explain(other[2],other[3],other[1])
                        neighbours.append((other[0],evidence.timestamp_utc,evidence.source_id,evidence.evidence_class))
                signal_context.append((rid,tuple(neighbours)))
    def repeated_groups(mapping, labels):
        result=[]
        for key, refs in sorted(mapping.items(),key=lambda x:(-len(x[1]),x[0])):
            check()
            if len(refs)<2: continue
            result.append({**dict(zip(labels,key)), 'count':len(refs),
                'sources':dict(sorted(Counter(s for _,s,_ in refs).items())),
                'distinct_days':len({d for _,_,d in refs}), 'ids':[rid for rid,_,_ in refs[:5]]})
            if len(result)>=MAX_NODES: break
        return result
    return {'records':len(rows),'limited':limited,'days':dict(sorted(by_day.items())),
        'sources':dict(sorted(by_source.items())), 'classes':dict(sorted(classes.items())),
        'timestamp_kinds':dict(sorted(kinds.items())),
        'nodes':repeated_groups(paths,('path','role')), 'entities':repeated_groups(entities,('kind','label')),
        'timeline':timeline, 'signals':signals, 'groups':groups, 'group_count':group_count, 'signal_context':signal_context,
        'associations':associations.report()}



def investigate(db, req, *, rules=Rules(), limit=MAX_ROWS, cancelled=lambda:False, graph=True):
    """One read snapshot, equal-length prior period, explicit sample bounds.

    No durable derived records. A timeout/cancellation is never an empty result.
    """
    _validate(req)
    if type(limit) is not int or not 1<=limit<=MAX_ROWS: raise ValueError('Limite invalide.')
    deadline=time.monotonic()+BUDGET
    def stopped(): return cancelled() or time.monotonic()>=deadline
    def check():
        if cancelled(): raise history.QueryCancelled('Analyse annulée.')
        if time.monotonic()>=deadline: raise TimeoutError('Analyse interrompue ; réduire la période.')
    length=(req.last-req.first).days+1
    prior=Request(req.category,req.first-timedelta(days=length),req.first-timedelta(days=1),req.source)
    check()
    try:
        with connection(db,readonly=True,timeout=1) as con:
            con.execute('PRAGMA trusted_schema=OFF'); con.set_progress_handler(lambda:int(stopped()),1000)
            con.execute('BEGIN')
            rows,limited=_read(con,req,rules,limit,check)
            current=_summarize(rows,limited,check,graph=graph)
            previous=None
            if prior.first>=MIN_DATE:
                rows,limited=_read(con,prior,rules,limit,check)
                previous=_summarize(rows,limited,check,graph=False)
    except sqlite3.OperationalError:
        check(); raise
    check()
    for summary in (current,previous):
        if summary is not None:
            summary['days_with_traces']=len(summary['days'])
            summary['days_without_selected_traces']=length-len(summary['days'])
    return {'request':req,'prior':prior if previous is not None else None,'current':current,'previous':previous,'limit':limit}


def text(report):
    req=report['request']; cur=report['current']; prev=report['previous']
    lines=[f'{req.category} · {req.first.isoformat()} → {req.last.isoformat()} (jours locaux entiers)',
        'Source : '+(explorer.LABELS[req.source] if req.source else 'toutes les sources admissibles'),
        f"{cur['records']} traces datées {'dans l’échantillon récent (limite atteinte)' if cur['limited'] else 'dans la sélection'}.",
        'Dates inconnues non attribuées. Une trace ne prouve pas une ouverture, une durée ni une présence humaine.',
        'Exclusions locales appliquées ; couverture continue inconnue. Les jours futurs éventuels sont inclus dans la période demandée.',
        '', 'Répartition des sources :']
    lines.extend(f'{explorer.LABELS[s]} : {n}' for s,n in cur['sources'].items())
    lines.append('Classes de preuve : '+', '.join(f'{k}={v}' for k,v in cur['classes'].items()))
    lines.append('Nature des dates : '+', '.join(f'{k}={v}' for k,v in cur['timestamp_kinds'].items()))
    if prev is not None:
        prior=report['prior']; lines.extend(('',f"Période précédente {prior.first} → {prior.last} : {prev['records']} traces {'(échantillon limité)' if prev['limited'] else ''}.", 'Comparaison de nombres de traces uniquement ; aucune hausse/baisse réelle déduite.'))
    if prev is not None:
        lines.append('Source : période précédente → actuelle (volumes de traces uniquement).')
        for sid in sorted(set(cur['sources'])|set(prev['sources'])):
            lines.append(f'{explorer.LABELS[sid]} : {prev["sources"].get(sid,0)} → {cur["sources"].get(sid,0)}')
    lines.append(f"{cur['days_with_traces']} jours avec trace sélectionnée, {cur['days_without_selected_traces']} jours sans trace sélectionnée ; absence de ligne ≠ inactivité.")
    if cur['limited']: lines.append('Échantillon tronqué : les jours sans trace sélectionnée peuvent contenir des traces non retenues.')
    lines.append('Jours comportant des traces :')
    lines.extend(f'{d} : {n}' for d,n in cur['days'].items())
    lines.extend(('', 'Graphe local de références — mêmes chemin littéral ET rôle, pas même identité physique ; 30 groupes maximum, 5 IDs par groupe :'))
    for node in cur['nodes']:
        links=' · '.join(f'{explorer.LABELS[s]} ({n})' for s,n in node['sources'].items())
        lines.append(f"{node['path']} [{node['role']}] · {node['count']} références sur {node['distinct_days']} jours distincts · {links} · IDs {', '.join(map(str,node['ids']))}")
    lines.extend(('', 'Domaines et noms de jeux répétés — regroupements de métadonnées déclarées, pas une identité ni une durée ; 30 groupes maximum :'))
    for node in cur['entities']:
        links=' · '.join(f'{explorer.LABELS[s]} ({n})' for s,n in node['sources'].items())
        lines.append(f"{node['label']} [{node['kind']}] · {node['count']} références sur {node['distinct_days']} jours distincts · {links} · IDs {', '.join(map(str,node['ids']))}")
    lines.extend(('', f"Regroupements temporels : {cur['group_count']} groupes dans la sélection ; séparation quand deux dates consécutives sont distantes de plus de 15 minutes. Ni sessions réelles, ni durées mesurées. 30 groupes affichés au maximum."))
    for group in cur['groups']:
        lines.append(f"{group['oldest_utc']} → {group['newest_utc']} · {group['count']} traces · IDs {', '.join(map(str,group['ids']))}")
    associations=cur.get('associations',{})
    lines.extend(('', 'ENGINE 3.0 — proximités entre sources (120 secondes maximum). Chaque trace est associée à la plus proche trace précédente dans l’ordre décroissant (date puis ID) de chaque autre source qualifiée ; ni causalité, ni preuve de présence, ni durée.'))
    for pair in associations.get('pairs',[]):
        labels=' / '.join(explorer.LABELS[s] for s in pair['sources'])
        lines.append(f"{labels} : {pair['count']} proximités dans la sélection")
        for example in pair['examples']:
            lines.append(f"  #{example['older_id']} ({example['older_class']}) / #{example['newer_id']} ({example['newer_class']}) · {example['delta_seconds']:.1f} s")
    lines.extend(('', 'Chronologie : 30 dernières traces (UTC), sans reconstruction fictive des intervalles :'))
    lines.extend(f'#{rid} · {stamp} · {explorer.LABELS[sid]} · {cls} · {kind}' for rid,stamp,sid,cls,kind in cur['timeline'])
    lines.extend(('', 'Diagnostic : signaux System enregistrés (30 maximum), pas des causes confirmées :'))
    contexts=dict(cur['signal_context'])
    for rid,stamp,label in cur['signals']:
        lines.append(f'#{rid} · {stamp} · {label}')
        for other,when,sid,cls in contexts.get(rid,()):
            lines.append(f'  Trace voisine (≤15 min) #{other} · {when} · {explorer.LABELS[sid]} · {cls} ; aucun lien causal établi.')
    if not cur['signals']: lines.append('Aucun signal dans la sélection ; cela ne prouve pas l’absence d’incident. Si nécessaire, import volontaire des signaux System.')
    lines.append('Aucune réparation automatique, aucun modèle distant, aucune donnée dérivée conservée.')
    return '\n'.join(lines)


def aggregate(report):
    """Only fixed-vocabulary aggregate counts, no IDs, paths, names or notes."""
    def period(req,summary):
        return {'first':req.first.isoformat(),'last':req.last.isoformat(),**{k:summary[k] for k in ('records','limited','days','sources','classes','timestamp_kinds','days_with_traces','days_without_selected_traces')}}
    return {'format':'orbit.intelligence.aggregate.v2','category':report['request'].category,'source_filter':report['request'].source,'sample_limit':report['limit'],
        'continuous_coverage_known':False,'unknown_dates_excluded':True,'current':period(report['request'],report['current']),
        'previous':period(report['prior'],report['previous']) if report['previous'] is not None else None}


def export_report(db,destination,req,*,rules=Rules()):
    destination=history.checked_export_destination(db,destination,'.json')
    report=aggregate(investigate(db,req,rules=rules,graph=False))
    history.checked_export_destination(db,destination,'.json')
    atomic_text(destination,json.dumps(report,ensure_ascii=False,indent=2,allow_nan=False)+'\n')
    return report['current']['records']
