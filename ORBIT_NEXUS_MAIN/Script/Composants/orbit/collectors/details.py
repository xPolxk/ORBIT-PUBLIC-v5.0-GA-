"""Explicit, local imports. No monitoring, credentials, command lines or content.
Imported event provenance is intentionally distinct from foreground observations.
"""
from dataclasses import dataclass, replace
from pathlib import Path
import csv
import hashlib
import io
import ntpath
import os
import re
import sqlite3
import stat
import shutil
import subprocess
import tempfile
import time
from threading import Lock
from urllib.parse import urlsplit, urlunsplit, unquote  # parsing only; no network
from orbit.core.credential_filter import filter_url, filter_title, changed_for_privacy
from orbit.collectors import sources
from orbit.core.db import connection
from orbit.core.chrome_sync import domain_excluded
# Same packaged modules as startup; no new native dependency contract.
from orbit.core import storage, chrome_sync
DOMAIN, PATH, FULL, PRECISIONS = chrome_sync.DOMAIN, chrome_sync.PATH, chrome_sync.FULL, chrome_sync.PRECISIONS

CHROME = 'Historique Chrome (import)'
STEAM = 'Bibliothèque Steam (import)'
VLC = 'Médias récents VLC (import)'
CAT_WEB = 'Visite enregistrée'
CAT_DOWNLOAD = 'Téléchargement Chrome'
CAT_GAME = 'Dernière activité Steam'
CAT_MEDIA = 'Média récent VLC'
SYSTEM = 'Journal System (import)'
CAT_SYSTEM = 'Signal système journalisé'
EDGE = 'Historique Edge (import)'
FIREFOX = 'Historique Firefox (import)'
IMPORT_SOURCES = (CHROME, STEAM, VLC, SYSTEM, EDGE, FIREFOX)
MAX_VISITS = 50_000
MAX_CHROME_BYTES = 256 * 1024 * 1024
# A quarantined reader must not double the active raw snapshot budget.
_CHROME_SNAPSHOT_LOCK = Lock()
MAX_MANIFESTS = 2_000
MAX_MANIFEST_BYTES_TOTAL = 64 * 1024 * 1024
MAX_TEXT = 2 * 1024 * 1024
EPOCH_US = 11_644_473_600_000_000

@dataclass(frozen=True)
class ImportResult:
    found: int
    inserted: int
    ignored: int
    limited: bool = False
    downloads_limited: bool = False
    downloads_unavailable: bool = False


def checked_local(path, *, directory=False):
    p = Path(os.path.abspath(os.fspath(path)))
    if not sources.local_path_candidate(p):
        raise ValueError('Choisissez un fichier ou dossier sur un disque local.')
    # Reject redirected ancestors and source files before reading them.
    for item in reversed((p, *p.parents)):
        info = item.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x00441400:
            raise ValueError('Lien ou point de réanalyse : import refusé.')
    if not (p.is_dir() if directory else p.is_file()):
        raise ValueError('Source locale incompatible.')
    return p


def _key(*parts):
    return 'import:' + hashlib.sha256('\0'.join(map(str, parts)).encode('utf-8')).hexdigest()


def _write(db, rows, found, ignored, limited=False):
    with connection(db,existing=True) as con:
        con.execute('BEGIN IMMEDIATE')
        if any(row[4] in (EDGE,FIREFOX) for row in rows):
            from orbit.core.storage import offline_browser_cutoffs
            cutoffs=offline_browser_cutoffs(con)
            filtered=[row for row in rows if row[4] not in cutoffs or row[3]>cutoffs[row[4]]]
            ignored+=len(rows)-len(filtered); rows=filtered
        existing=set()
        for offset in range(0,len(rows),400):
            keys=[row[0] for row in rows[offset:offset+400]]
            existing.update(con.execute('SELECT shortcut_path,event_time,source FROM events WHERE shortcut_path IN ('+','.join('?' for _ in keys)+')',keys))
        fresh=[]
        for row in rows:
            identity=(row[0],row[3],row[4])
            if identity not in existing:
                fresh.append(row); existing.add(identity)
        before = con.total_changes
        con.executemany(sources._INSERT_SQL, fresh)
        inserted = con.total_changes - before
    return ImportResult(found, inserted, ignored, limited)


def _legacy_url(raw):
    """Legacy normalized form used only for the existing hashed visit identity."""
    if not isinstance(raw, str) or not raw or len(raw) > 16384 or any(ord(c)<32 or ord(c)==127 for c in raw):
        return None
    try:
        u = urlsplit(raw)
        if u.scheme.lower() not in ('http', 'https') or not u.hostname or u.username is not None or u.password is not None:
            return None
        if '\\' in u.netloc or any(c.isspace() for c in u.netloc):
            return None
        _ = u.port  # reject invalid port
        return urlunsplit((u.scheme.lower(), u.netloc, u.path or '/', '', ''))
    except ValueError:
        return None


def safe_url(raw):
    """HTTP(S) origin with hostname only; discard port, path, query and fragment."""
    return _safe_origin(_legacy_url(raw))


def _safe_origin(legacy):
    if legacy is None:
        return None
    u = urlsplit(legacy)
    try:
        host = u.hostname.rstrip('.').encode('idna').decode('ascii').lower()
        if not host or any(c in host for c in '%\\/@?#') or any(c.isspace() for c in host):
            return None
        if ':' in host:
            import ipaddress
            host = '[' + str(ipaddress.IPv6Address(host)) + ']'
        elif not all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label) for label in host.split('.')):
            return None
        return u.scheme.lower() + '://' + host
    except (ValueError, UnicodeError):
        return None


def chrome_url(raw, precision=DOMAIN):
    """Return only explicitly opted-in HTTP(S) detail; never retain userinfo."""
    if precision not in PRECISIONS:
        raise ValueError('Précision Chrome invalide.')
    legacy = _legacy_url(raw)
    origin = _safe_origin(legacy)
    return _detailed_url(raw, legacy, origin, precision)


def _detailed_url(raw, legacy, origin, precision):
    if origin is None or precision == DOMAIN:
        return origin
    # Reject ambiguous browser parsing (including backslashes and whitespace).
    if '\\' in raw or any(c.isspace() for c in raw):
        return None
    candidate = filter_url(raw, full=precision == FULL)
    return candidate if candidate else origin


def _chrome_title(title, host, precision):
    if precision == DOMAIN or not isinstance(title, str):
        return host
    clean = ' '.join(title[:4096].split())
    clean = ''.join(c for c in clean if c.isprintable())[:512]
    return filter_title(clean) or host


def _signature(path):
    st = path.stat()
    return (st.st_size, st.st_mtime_ns, st.st_ino)


def _check_sidecars(path):
    if any(os.path.lexists(str(path)+suffix) for suffix in ('-wal','-shm','-journal')):
        raise ValueError('Fermez complètement Chrome (y compris en arrière-plan) puis réessayez. Journal SQLite présent ; aucune visite importée.')


def _chrome_path(db, path, rules, limit):
    if not 1 <= limit <= MAX_VISITS:
        raise ValueError('Limite d’import invalide.')
    path = checked_local(path)
    if path.name != 'History' or os.path.samefile(db, path):
        raise ValueError('Choisissez uniquement le fichier History de votre profil Chrome.')
    if rules.excludes(str(path), 'chrome.exe'):
        raise ValueError('Chrome ou ce profil est exclu des collectes.')
    return path


def _chrome_records(con, limit, *, before=None, after_id=None, precision=DOMAIN):
    con.execute('PRAGMA trusted_schema=OFF')
    con.execute('PRAGMA query_only=ON')
    for table in ('visits','urls'):
        if con.execute('SELECT type FROM sqlite_master WHERE name=?',(table,)).fetchone() != ('table',):
            raise ValueError('Le schéma de cette base Chrome n’est pas reconnu.')
    title = 'u.title' if precision != DOMAIN and any(r[1]=='title' for r in con.execute('PRAGMA table_info(urls)')) else 'NULL'
    sql=f'''SELECT v.id,v.visit_time,u.url,{title} FROM visits v
          JOIN urls u ON u.id=v.url WHERE (v.transition & 255) NOT IN (3,4)'''
    args=[]
    if before is not None:
        sql+=' AND (v.visit_time < ? OR (v.visit_time = ? AND v.id < ?))'
        args.extend((before[0],before[0],before[1]))
    if after_id is not None:
        sql += ' AND v.id > ?'
        args.append(after_id)
        return con.execute(sql+' ORDER BY v.id ASC LIMIT ?',(*args,limit+1))
    return con.execute(sql+' ORDER BY v.visit_time DESC,v.id DESC LIMIT ?',(*args,limit+1))


@dataclass(frozen=True)
class ChromeBatch:
    # Only consent-scoped rows and hashed visit identities leave the read lane.
    rows: tuple
    found: int
    ignored: int
    limited: bool
    high_id: int = 0
    downloads_limited: bool = False
    reset_detected: bool = False
    newest_limited: bool = False
    downloads_unavailable: bool = False


def _prepare_records(path, records, limit, *, precision=DOMAIN):
    if precision not in PRECISIONS: raise ValueError("Précision Chrome invalide.")
    rows=[]; ignored=0; found=0; boundary=None; limited=False; high_id=0
    # Consume the SQL cursor directly: no materialized raw URL list.
    # urllib may still retain its bounded parsing cache.
    for record in records:
        visit_id, raw_stamp, raw = record[:3]
        title = record[3] if len(record)>3 else None
        if found == limit:
            limited=True
            break
        found+=1
        boundary=(raw_stamp,visit_id)
        if type(visit_id) is int: high_id=max(high_id,visit_id)
        legacy=_legacy_url(raw)
        origin=_safe_origin(legacy)
        url=_detailed_url(raw,legacy,origin,precision)
        if not url or type(raw_stamp) is not int or type(visit_id) is not int:
            ignored+=1; continue
        try:
            stamp=(raw_stamp-EPOCH_US)/1_000_000
        except OverflowError:
            ignored+=1; continue
        # Preserve the old hashed visit identity independently of precision.
        key=_key(CHROME, str(path).casefold(),visit_id,raw_stamp,legacy)
        host=urlsplit(origin).hostname
        name=host if precision != DOMAIN and changed_for_privacy(raw) else _chrome_title(title,host,precision)
        description={DOMAIN:'Hôte seul.',PATH:'Chemin sans paramètres ni fragment.',FULL:'Adresse détaillée ; paramètres sensibles connus filtrés.'}[precision]
        rows.append((key,url,name,stamp,CHROME,sources.REL_MEDIUM,CAT_WEB,
                     'Visite enregistrée par Chrome ; redirection ou synchronisation possible. '+description+' Ne prouve pas une lecture humaine.'))
    return ChromeBatch(tuple(rows),found,ignored,limited,high_id),boundary


def _download_batch(con, path, rules, limit, precision):
    """Bounded read of Chromium download metadata, not contents or credentials."""
    if con.execute("SELECT type FROM sqlite_master WHERE name='downloads'").fetchone() != ('table',):
        return ChromeBatch((),0,0,False)
    columns={r[1] for r in con.execute('PRAGMA table_info(downloads)')}
    if not {'id','target_path','start_time','state'} <= columns:
        raise ValueError('Schéma des téléchargements Chrome incompatible.')
    chains=con.execute("SELECT type FROM sqlite_master WHERE name='downloads_url_chains'").fetchone()==('table',)
    if chains:
        chains={'id','chain_index','url'} <= {r[1] for r in con.execute('PRAGMA table_info(downloads_url_chains)')}
    # First URL is the original request; avoid referrer, cookies and headers.
    raw_url=('(SELECT url FROM downloads_url_chains c WHERE c.id=d.id ORDER BY chain_index LIMIT 1)' if chains else
             'd.url' if 'url' in columns else 'NULL')
    optional=lambda name: 'd.'+name if name in columns else 'NULL'
    local_column="COALESCE(NULLIF(d.target_path,''),d.current_path)" if 'current_path' in columns else "d.target_path"
    sql=f"SELECT d.id,{local_column},d.start_time,d.state,{optional('end_time')},{optional('received_bytes')},{optional('total_bytes')},{raw_url} FROM downloads d ORDER BY d.start_time DESC,d.id DESC LIMIT ?"
    rows=[]; found=ignored=0; limited=False
    for id_,local,start,state,end,received,total,raw in con.execute(sql,(limit+1,)):
        if found==limit:
            limited=True; break
        found+=1
        if (type(id_) is not int or type(start) is not int or type(state) is not int or not isinstance(local,str)
                or len(local)>4096 or not local or any(ord(c)<32 for c in local) or rules.excludes(local,'chrome.exe')):
            ignored+=1; continue
        # Unknown/non-web origin is intentionally not imported: cannot enforce domain rules.
        url=chrome_url(raw,precision)
        if not url:
            ignored+=1; continue
        stamp_raw=end if state in (1,2,3) and type(end) is int and end>=start else start
        try: stamp=(stamp_raw-EPOCH_US)/1_000_000
        except OverflowError:
            ignored+=1; continue
        label={0:'En cours',1:'Terminé',2:'Annulé',3:'Interrompu'}.get(state,'État inconnu')
        size=lambda n: str(n)+' octets' if type(n) is int and n>=0 else 'inconnue'
        name=ntpath.basename(local.rstrip('\\/')) or local
        key=_key(CHROME,'download-v1',str(path).casefold(),id_,start,state)
        note=f'Téléchargement enregistré par Chrome ; état : {label}. Reçus : {size(received)} ; total : {size(total)}. Chemin local : {local}'
        rows.append((key,url,name,stamp,CHROME,sources.REL_MEDIUM,CAT_DOWNLOAD,note))
    return ChromeBatch(tuple(rows),found,ignored,limited)


def _with_downloads(batch, con, path, rules, limit, precision):
    try:
        downloads=_download_batch(con,path,rules,limit,precision)
    except (ValueError,sqlite3.OperationalError):
        return replace(batch,downloads_unavailable=True)
    # Keep visit pagination independent. A download cap is reported separately
    # by the status, not mistaken for a visit continuation cursor.
    return replace(batch,rows=batch.rows+downloads.rows,found=batch.found+downloads.found,
                   ignored=batch.ignored+downloads.ignored,downloads_limited=downloads.limited)


def _chrome_write(db, batch, now, domains, *, progress=None):
    now = time.time() if now is None else now
    rows=[]; ignored=batch.ignored
    for row in batch.rows:
        stamp=row[3]
        if not 0 < stamp <= now+300:
            ignored+=1; continue
        if domains and domain_excluded(urlsplit(safe_url(row[1]) or "").hostname, domains):
            ignored+=1; continue
        rows.append(row)
    # Avoid attempting 50 000 duplicate INSERTs on each sync: AUTOINCREMENT
    # can advance even on ON CONFLICT DO NOTHING. Exact identity, in batches.
    with connection(db,existing=True) as con:
        con.execute('BEGIN IMMEDIATE')
        from orbit.core.storage import chrome_ignore_before, _chrome_domain_policy
        cutoff=chrome_ignore_before(con)
        if cutoff is not None:
            filtered=[row for row in rows if row[3]>cutoff]
            ignored += len(rows)-len(filtered)
            rows=filtered
        domain_policy=_chrome_domain_policy(con)
        if domain_policy:
            filtered=[row for row in rows if not any(row[3]<=cut and domain_excluded(urlsplit(safe_url(row[1]) or "").hostname,(domain,)) for domain,cut in domain_policy)]
            ignored+=len(rows)-len(filtered)
            rows=filtered
        existing=set()
        for offset in range(0,len(rows),400):
            keys=[row[0] for row in rows[offset:offset+400]]
            existing.update(con.execute(
                'SELECT shortcut_path,event_time,source FROM events WHERE shortcut_path IN ('+
                ','.join('?' for _ in keys)+') AND source=?', (*keys,CHROME)))
        fresh=[]
        for row in rows:
            identity=(row[0],row[3],row[4])
            if identity not in existing:
                fresh.append(row); existing.add(identity)
        before=con.total_changes
        con.executemany(sources._INSERT_SQL,fresh)
        inserted=con.total_changes-before
        if progress is not None:
            _save_chrome_progress(con,*progress)
    return ImportResult(batch.found,inserted,ignored,batch.limited)


def prepare_manual_chrome(db, path, rules, *, limit=MAX_VISITS, precision=DOMAIN):
    path = _chrome_path(db,path,rules,limit)
    _check_sidecars(path)
    signature = _signature(path)
    con = sqlite3.connect(path.as_uri()+'?mode=ro&immutable=1', uri=True, timeout=1)
    try:
        batch,_ = _prepare_records(path,_chrome_records(con,limit,precision=precision),limit,precision=precision)
    finally:
        con.close()
    _check_sidecars(path)
    if signature != _signature(path):
        raise ValueError('La base Chrome a changé pendant la lecture. Fermez Chrome puis réessayez.')
    return batch


def commit_manual_chrome(db, batch, *, now=None, domains=()):
    return _chrome_write(db,batch,now,domains)


def chrome_import(db, path, rules, *, now=None, limit=MAX_VISITS, domains=(), precision=DOMAIN):
    return commit_manual_chrome(db,prepare_manual_chrome(db,path,rules,limit=limit,precision=precision),now=now,domains=domains)


def _file_digest(path, destination=None, *, expected_size=None):
    """Bounded read-only copy/hash; no SQLite connection to the original."""
    h=hashlib.sha256(); total=0
    with path.open('rb') as source:
        if destination is None:
            target=None
        else:
            target=destination.open('xb')
        try:
            while True:
                chunk=source.read(1024*1024)
                if not chunk: break
                total+=len(chunk)
                if total>MAX_CHROME_BYTES or (expected_size is not None and total>expected_size):
                    raise ValueError('Base Chrome trop volumineuse pour cet import sécurisé.')
                h.update(chunk)
                if target is not None: target.write(chunk)
        finally:
            if target is not None: target.close()
    if expected_size is not None and total != expected_size:
        raise ValueError('La base Chrome a changé ; import reporté.')
    return h.digest()


def _snapshot_state(path):
    """Only a clean rollback journal (empty/zero header) or WAL may be copied.
    Unknown/active rollback journals are never replayed against the source.
    """
    wal=Path(str(path)+'-wal'); journal=Path(str(path)+'-journal')
    files=[path]
    if os.path.lexists(wal): files.append(checked_local(wal))
    journal_state=None
    if os.path.lexists(journal):
        journal=checked_local(journal)
        with journal.open('rb') as f: header=f.read(28)
        if any(header):
            raise ValueError('Chrome effectue une transaction ; import reporté.')
        journal_state=(_signature(journal),header)
    sizes=tuple((p,_signature(p)) for p in files)
    if sum(s[0] for _,s in sizes)>MAX_CHROME_BYTES:
        raise ValueError('Base Chrome et journal trop volumineux (limite 256 Mio).')
    return sizes,journal_state


def _snapshot_chrome(path, directory, limit, *, before=None, with_fingerprint=False, precision=DOMAIN, after_id=None, downloads=False, rules=None, newest_after=None):
    """Read a stable, bounded copy. SQLite recovery touches temporary files only.
    Re-read content to detect changes even if the OS has not updated mtime.
    This is best-effort, not a transactional backup of a live browser.
    """
    initial=_snapshot_state(path)
    files=initial[0]; digests={}
    if shutil.disk_usage(directory).free < sum(sig[0] for _,sig in files)+16*1024*1024:
        raise ValueError('Espace temporaire insuffisant pour la copie Chrome.')
    for source,_sig in files:
        digests[source]=_file_digest(source,directory/source.name,expected_size=_sig[0])
    if initial!=_snapshot_state(path):
        raise ValueError('La base Chrome a changé ; import reporté.')
    for source,_sig in files:
        if digests[source]!=_file_digest(source,expected_size=_sig[0]):
            raise ValueError('La base Chrome a changé ; import reporté.')
    if initial!=_snapshot_state(path):
        raise ValueError('La base Chrome a changé ; import reporté.')
    con=sqlite3.connect(directory/'History',timeout=1)
    try:
        con.execute('PRAGMA trusted_schema=OFF')
        if con.execute('PRAGMA quick_check').fetchall()!=[('ok',)]:
            raise ValueError('Copie Chrome incohérente ; import reporté.')
        batch,boundary=_prepare_records(path,_chrome_records(con,limit,before=before,after_id=after_id,precision=precision),limit,precision=precision)
        # A reset with lower IDs must trigger a full read, not hide new records.
        if after_id is not None and con.execute("SELECT COALESCE(MAX(id),0) FROM visits").fetchone()[0] < after_id:
            batch,boundary=_prepare_records(path,_chrome_records(con,limit,precision=precision),limit,precision=precision)
            batch=replace(batch,reset_detected=True)
        if newest_after is not None:
            fresh,_=_prepare_records(path,_chrome_records(con,limit,after_id=newest_after,precision=precision),limit,precision=precision)
            batch=replace(batch,rows=fresh.rows+batch.rows,found=fresh.found+batch.found,
                          ignored=fresh.ignored+batch.ignored,high_id=fresh.high_id if fresh.limited else max(fresh.high_id,batch.high_id),newest_limited=fresh.limited)
        if downloads:
            batch=_with_downloads(batch,con,path,rules,limit,precision)
        fingerprint=hashlib.sha256(repr(tuple((source.name,digests[source].hex()) for source,_ in files)).encode()).hexdigest()
        return (batch,boundary,fingerprint) if with_fingerprint else batch
    finally:
        con.close()


class ChromeCache:
    """In-session optimization; incomplete pagination also has a durable checkpoint."""
    def __init__(self):
        self.key = None
        self.checked = 0.0
        self.before = None
        self.scope = None
        self.origin = None
        self.high_id = None
        self.reconciled = 0.0
        self.downloads_limited = self.downloads_unavailable = False

    def invalidate(self):
        self.key = self.before = self.scope = self.origin = None
        self.high_id = None
        self.reconciled = 0.0
        self.downloads_limited = self.downloads_unavailable = False


CHROME_TEMP_PREFIX='orbit-chrome-owned-'
CHROME_TEMP_MARKER='.orbit-temp-owner'
CHROME_TEMP_MAGIC='ORBIT CHROME SNAPSHOT v1'
CHROME_TEMP_FILES={CHROME_TEMP_MARKER,'History','History-wal','History-shm','History-journal'}


def _owned_temp_files(root, directory, *, now):
    # Never follow links or remove a directory by prefix alone. Old unmarked
    # copies remain untouched. Only known snapshot files, no recursion.
    if directory.parent != root or not re.fullmatch(re.escape(CHROME_TEMP_PREFIX)+r'[a-z0-9_]{8}',directory.name):
        return None
    try:
        directory=checked_local(directory,directory=True)
        if now-directory.stat().st_mtime < 3600:
            return None
        files=list(directory.iterdir())
        if not files or any(p.name not in CHROME_TEMP_FILES for p in files):
            return None
        for path in files:
            checked_local(path)
            if path.stat().st_nlink != 1:
                return None
        marker=directory/CHROME_TEMP_MARKER
        if marker.stat().st_size != len(CHROME_TEMP_MAGIC) or marker.read_text(encoding='ascii') != CHROME_TEMP_MAGIC:
            return None
        return files
    except (OSError,ValueError,UnicodeError):
        return None


def owned_temp_orphans(*, now=None, root=None):
    root=checked_local(root if root is not None else tempfile.gettempdir(),directory=True)
    now=time.time() if now is None else now
    return tuple(p for p in root.iterdir() if _owned_temp_files(root,p,now=now) is not None)


def cleanup_owned_temp(candidates, *, now=None, root=None):
    # Explicit confirmation required in the UI. Re-check each path at deletion.
    root=checked_local(root if root is not None else tempfile.gettempdir(),directory=True)
    now=time.time() if now is None else now
    removed=0
    for directory in candidates:
        files=_owned_temp_files(root,Path(directory),now=now)
        if files is None: continue
        for path in sorted(files,key=lambda p:p.name==CHROME_TEMP_MARKER):
            checked_local(path)
            if path.stat().st_nlink!=1: raise ValueError('Copie temporaire modifiée ; nettoyage interrompu.')
            path.unlink()
        Path(directory).rmdir()
        removed+=1
    return removed


def _chrome_scope_digest(db,path,rules,domains,limit,inode,precision=DOMAIN):
    # Canonical across process restarts (frozenset repr order is not stable).
    return _key('chrome-progress-v1',str(db),str(path),tuple(sorted(rules.apps)),rules.folders,tuple(domains),limit,inode,precision)


def _read_chrome_progress(db, scope):
    with connection(db,readonly=True,timeout=1) as con:
        if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='orbit_chrome_progress'").fetchone() is None:
            return None,None
        row=con.execute('SELECT before_time,before_id,origin FROM orbit_chrome_progress WHERE id=1 AND scope=?',(scope,)).fetchone()
    if row is None: return None,None
    stamp,visit_id,origin=row
    if type(stamp) is not int or type(visit_id) is not int or not isinstance(origin,str) or not re.fullmatch(r'[0-9a-f]{64}',origin):
        raise ValueError('Repère Chrome invalide ; import reporté.')
    return (stamp,visit_id),origin


def _save_chrome_progress(con,scope,cursor,origin):
    # Same transaction as event inserts. A failed commit never advances it.
    if cursor is None:
        if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='orbit_chrome_progress'").fetchone():
            con.execute('DELETE FROM orbit_chrome_progress WHERE id=1')
        return
    con.execute("""CREATE TABLE IF NOT EXISTS orbit_chrome_progress (
      id INTEGER PRIMARY KEY CHECK(id=1), scope TEXT NOT NULL,
      before_time INTEGER NOT NULL, before_id INTEGER NOT NULL, origin TEXT NOT NULL)""")
    con.execute('INSERT INTO orbit_chrome_progress VALUES(1,?,?,?,?) ON CONFLICT(id) DO UPDATE SET scope=excluded.scope,before_time=excluded.before_time,before_id=excluded.before_id,origin=excluded.origin',(scope,cursor[0],cursor[1],origin))


@dataclass(frozen=True)
class PreparedChrome:
    path: Path
    batch: ChromeBatch | None
    cache_key: object
    limit: int
    unchanged: bool = False
    scope: object = None
    before: tuple | None = None
    next_before: tuple | None = None
    origin: object = None
    fingerprint: str | None = None
    incremental: bool = False


def prepare_chrome(db, path, rules, *, limit=MAX_VISITS, domains=(), cache=None, precision=DOMAIN, downloads=False):
    """Read-only lane. Never write to the application DB or to Chrome."""
    path=_chrome_path(db,path,rules,limit)
    state = _snapshot_state(path) if cache is not None else None
    scope = _chrome_scope_digest(db,path,rules,domains,limit,state[0][0][1][2] if state is not None else None,precision)
    if downloads: scope=_key(scope,"downloads-consented-v1")
    key = (scope,state)
    before,origin=None,None
    if cache is not None:
        if cache.scope == scope:
            before,origin=cache.before,cache.origin
        else:
            before,origin=_read_chrome_progress(db,scope)
    if cache is not None and before is None and cache.key == key and cache.reconciled > 0 and time.monotonic()-cache.reconciled < 900:
        return PreparedChrome(path,None,key,limit,True)
    incremental=(cache is not None and cache.scope==scope and before is None and cache.high_id is not None
                 and cache.reconciled>0 and time.monotonic()-cache.reconciled<900)
    if not _CHROME_SNAPSHOT_LOCK.acquire(blocking=False):
        raise ValueError('Une copie Chrome est déjà en cours ; nouvel essai différé.')
    try:
        temp_root=checked_local(tempfile.gettempdir(),directory=True)
        with tempfile.TemporaryDirectory(prefix=CHROME_TEMP_PREFIX,dir=temp_root) as tmp:
            (Path(tmp)/CHROME_TEMP_MARKER).write_text(CHROME_TEMP_MAGIC,encoding='ascii')
            batch,boundary,fingerprint=_snapshot_chrome(path,Path(tmp),limit,before=before,with_fingerprint=True,precision=precision,
                after_id=cache.high_id if incremental else None,downloads=downloads,rules=rules,
                newest_after=cache.high_id if cache is not None and before is not None and cache.scope==scope else None)

    finally:
        _CHROME_SNAPSHOT_LOCK.release()
    if batch.reset_detected: incremental=False
    origin=origin if before is not None else fingerprint
    after = _snapshot_state(path) if cache is not None else None
    next_before=None
    if cache is not None and batch.newest_limited and before is not None:
        next_before=before
    elif cache is not None and batch.limited and not incremental:
        stamp,visit_id=boundary
        if type(visit_id) is not int or type(stamp) is not int:
            raise ValueError('Pagination Chrome : clé de visite invalide.')
        next_before=(stamp,visit_id)
        if before is not None and next_before>=before:
            raise ValueError('Pagination Chrome : curseur incohérent.')
    # Advance only after a successful writer commit. A changing source is
    # revisited from the newest page after this pass, rather than marked complete.
    return PreparedChrome(path,batch,key if state==after else None,limit,
                          False,scope,before,next_before,origin,fingerprint,incremental)


def commit_chrome(db, prepared, *, now=None, limit=MAX_VISITS, domains=(), cache=None):
    """Writer lane. Caller validates consent/rules/storage before admitting commit."""
    if prepared.limit != limit:
        raise ValueError("Limite Chrome modifiée pendant la lecture.")
    if prepared.unchanged:
        return ImportResult(0,0,0,downloads_limited=bool(cache and cache.downloads_limited),
                            downloads_unavailable=bool(cache and cache.downloads_unavailable))
    progress=(prepared.scope,prepared.next_before,prepared.origin) if cache is not None else None
    result=_chrome_write(db,prepared.batch,now,domains,progress=progress)
    if cache is not None:
        same_scope=cache.scope==prepared.scope
        if not same_scope or prepared.batch.reset_detected or (not prepared.incremental and prepared.before is None):
            cache.high_id=0
        cache.high_id=max(cache.high_id or 0,prepared.batch.high_id)
        cache.scope=prepared.scope
        cache.before=prepared.next_before
        cache.origin=prepared.origin
        complete=(prepared.next_before is None and prepared.cache_key is not None
                  and prepared.fingerprint==prepared.origin and not prepared.batch.limited and not prepared.batch.newest_limited)
        if not prepared.incremental:
            if complete: cache.reconciled=time.monotonic()
            else: cache.reconciled=0.0
        cache.key=prepared.cache_key if complete else None
        cache.checked=time.monotonic()
        cache.downloads_limited=prepared.batch.downloads_limited
        cache.downloads_unavailable=prepared.batch.downloads_unavailable
        if not complete and not result.limited:
            result=replace(result,limited=True)  # a fresh pass is required
    if prepared.batch.downloads_limited or prepared.batch.downloads_unavailable:
        result=replace(result,downloads_limited=prepared.batch.downloads_limited,downloads_unavailable=prepared.batch.downloads_unavailable)
    return result


def chrome_sync_import(db, path, rules, *, now=None, limit=MAX_VISITS, domains=(), cache=None, precision=DOMAIN, downloads=False):
    prepared=prepare_chrome(db,path,rules,limit=limit,domains=domains,cache=cache,precision=precision,downloads=downloads)
    return commit_chrome(db,prepared,now=now,limit=limit,domains=domains,cache=cache)


# Minimal bounded parser for the quoted KeyValues structure of appmanifest ACF.
_TOKEN = re.compile(r'\s+|//[^\r\n]*|"((?:\\.|[^"\\])*)"|([{}])')


def parse_manifest(text):
    tokens=[]; pos=0
    while pos<len(text):
        match=_TOKEN.match(text,pos)
        if not match:
            raise ValueError('Format ACF non reconnu.')
        pos=match.end()
        if match.group(1) is not None:
            tokens.append(('string', re.sub(r'\\([\\"])',r'\1',match.group(1))))
        elif match.group(2):
            tokens.append((match.group(2),''))
        if len(tokens)>100_000:
            raise ValueError('Manifeste trop complexe.')
    if len(tokens)<3 or tokens[0] != ('string','AppState') or tokens[1][0]!='{':
        raise ValueError('AppState manquant.')
    fields={}; idx=2; depth=1
    while idx < len(tokens):
        kind,key=tokens[idx]; idx+=1
        if kind=='}':
            depth-=1
            if depth==0:
                if idx!=len(tokens): raise ValueError('Données ACF supplémentaires.')
                return fields
            continue
        if kind!='string' or idx>=len(tokens):
            raise ValueError('Clé ACF invalide.')
        typ,value=tokens[idx]; idx+=1
        if typ=='{':
            depth+=1
            if depth>64: raise ValueError('ACF trop imbriqué.')
        elif typ=='string':
            if depth==1 and key.casefold() in ('appid','name','lastplayed'):
                normalized=key.casefold()
                if normalized in fields: raise ValueError('Champ ACF ambigu.')
                fields[normalized]=value
        else:
            raise ValueError('Valeur ACF invalide.')
    raise ValueError('ACF incomplet.')


@dataclass(frozen=True)
class ReferenceBatch:
    rows: tuple
    found: int
    ignored: int
    limited: bool = False


def commit_references(db, batch):
    return _write(db, batch.rows, batch.found, batch.ignored, batch.limited)


def prepare_steam(directory, rules, *, now=None):
    directory=checked_local(directory,directory=True)
    if directory.name.casefold()!='steamapps':
        raise ValueError('Choisissez le dossier steamapps de votre bibliothèque locale.')
    if rules.excludes(str(directory),'steam.exe'):
        raise ValueError('Steam ou cette bibliothèque est exclu.')
    rows=[]; found=ignored=total_bytes=0; limited=False
    now=time.time() if now is None else now
    # No recursion, no account configuration, no logs or network.
    with os.scandir(directory) as entries:
        for index, entry in enumerate(entries):
            if index >= 20_000:
                limited=True; break
            m=re.fullmatch(r'appmanifest_(\d+)\.acf',entry.name,re.I)
            if not m: continue
            if found>=MAX_MANIFESTS:
                limited=True; break
            found+=1
            try:
                file=checked_local(entry.path)
                if rules.excludes(str(file),'steam.exe'): raise ValueError('Manifeste exclu.')
                sig=_signature(file)
                if sig[0]>MAX_TEXT: raise ValueError('Taille ACF excessive.')
                if total_bytes+sig[0]>MAX_MANIFEST_BYTES_TOTAL:
                    limited=True; break
                total_bytes+=sig[0]
                with file.open('r',encoding='utf-8-sig') as stream:
                    text=stream.read(MAX_TEXT+1)
                if len(text)>MAX_TEXT or sig!=_signature(file): raise ValueError('ACF instable.')
                fields=parse_manifest(text)
                appid=fields['appid']; name=fields['name'].strip()
                stamp=int(fields['lastplayed'])
                if appid!=m.group(1) or not name or len(name)>1024 or any(ord(c)<32 for c in name) or not 0<stamp<=now+300:
                    raise ValueError('Métadonnées non exploitables.')
                rows.append((_key(STEAM,appid,stamp),'',name,stamp,STEAM,sources.REL_MEDIUM,CAT_GAME,
                             f'AppID {appid} ; champ LastPlayed du manifeste local. Dernière activité déclarée, pas un journal de lancement ni une attribution à un compte.'))
            except (OSError,ValueError,KeyError,UnicodeError):
                ignored+=1
    return ReferenceBatch(tuple(sorted(rows)),found,ignored,limited)


def steam_import(db, directory, rules, *, now=None):
    return commit_references(db, prepare_steam(directory,rules,now=now))


def vlc_local_media(value):
    if not isinstance(value,str) or not value or len(value)>16384 or any(ord(c)<32 for c in value): return None
    try:
        if value.lower().startswith('file:'):
            u=urlsplit(value)
            if u.netloc or u.query or u.fragment: return None
            value=unquote(u.path)
            if re.match(r'^/[a-zA-Z]:/',value): value=value[1:]
        if any(ord(c)<32 for c in value): return None
        value=ntpath.normpath(value)
        drive,tail=ntpath.splitdrive(value)
        if not re.fullmatch(r'[A-Za-z]:',drive) or not tail.startswith('\\') or ':' in tail: return None
        # Lexical check only; never open or resolve the actual media.
        if not ntpath.basename(value): return None
        return value
    except (ValueError,TypeError):
        return None


def prepare_vlc_values(values, rules):
    rows=[]; found=ignored=0; limited=False
    for value in values:
        if found>=1000: limited=True; break
        found+=1
        path=vlc_local_media(value)
        if not path or rules.excludes(path,'vlc.exe'):
            ignored+=1; continue
        rows.append((_key(VLC,path.casefold()),path,ntpath.basename(path),0,VLC,sources.REL_LOW,CAT_MEDIA,
                     'Référence dans les médias récents VLC. Date de lecture inconnue ; la position de reprise n’est pas un horodatage.'))
    return ReferenceBatch(tuple(rows),found,ignored,limited)


def vlc_import_values(db, values, rules):
    return commit_references(db, prepare_vlc_values(values,rules))


def prepare_vlc(path,rules):
    path=checked_local(path)
    if path.name.casefold()!='vlc-qt-interface.ini' or path.stat().st_size>MAX_TEXT:
        raise ValueError('Choisissez le fichier vlc-qt-interface.ini (format récent VLC compatible).')
    if rules.excludes(str(path),'vlc.exe'):
        raise ValueError('VLC ou ce fichier de configuration est exclu.')
    # Qt's INI reader handles QStringList escaping, including commas in names.
    # Never call setValue/sync, never use platform-native settings/registry.
    from PySide6.QtCore import QSettings
    signature=_signature(path)
    digest=_file_digest(path,expected_size=signature[0])
    settings=QSettings(str(path),QSettings.Format.IniFormat)
    settings.setFallbacksEnabled(False)
    if not settings.contains('RecentsMRL/list'):
        raise ValueError('Liste RecentsMRL absente : cette version de VLC ou ses réglages ne fournissent pas cette source.')
    values=settings.value('RecentsMRL/list',[],type=list)
    if settings.status()!=QSettings.Status.NoError or _signature(path)!=signature or _file_digest(path,expected_size=signature[0])!=digest:
        raise ValueError('Configuration VLC illisible ou modifiée pendant la lecture.')
    if not isinstance(values,list): raise ValueError('Liste VLC non reconnue.')
    return prepare_vlc_values(values,rules)


def vlc_import(db,path,rules):
    return commit_references(db,prepare_vlc(path,rules))


@dataclass(frozen=True)
class Process:
    name: str
    pid: int
    memory_kib: int | None
    importance: str
    session_id: int | None = None
    cpu_seconds: float | None = None
    read_bytes: int | None = None
    write_bytes: int | None = None
    age_seconds: float | None = None
    parent_pid: int | None = None


# Names only are not authentication or a safe-to-stop recommendation.
_CORE={'system','system idle process','registry','smss.exe','csrss.exe','wininit.exe','winlogon.exe','services.exe','lsass.exe','lsaiso.exe'}
_SUPPORT={'svchost.exe','explorer.exe','dwm.exe','taskhostw.exe','fontdrvhost.exe','spoolsv.exe','audiodg.exe','sihost.exe','searchhost.exe','runtimebroker.exe'}


def importance(name):
    n=name.casefold()
    if n in _CORE: return 'Système essentiel présumé'
    if n in _SUPPORT: return 'Composant Windows présumé'
    return 'Non déterminée'


def parse_tasklist(text,rules):
    out=[]
    for row in csv.reader(io.StringIO(text)):
        if len(row)!=5: continue
        name,pid,_,session_id,memory=row
        if not pid.isascii() or not pid.isdigit() or not name or name.casefold() in rules.apps: continue
        # Tasklist localizes thousands separators and unit. Only digits and
        # grouping spaces/punctuation are accepted; unknown remains unknown.
        m=re.fullmatch(r'([0-9][0-9\s,.\u00a0\u202f]*)\s*(?:K|KB|Ko)',memory.strip(),re.I)
        kib=int(re.sub(r'[^0-9]','',m.group(1))) if m else None
        session=int(session_id) if session_id.isascii() and session_id.isdigit() else None
        out.append(Process(name,int(pid),kib,importance(name),session))
    return sorted(out,key=lambda p:(-(p.memory_kib if p.memory_kib is not None else -1),p.name.casefold(),p.pid))


def windows_critical(pid):
    """Read-only Windows critical-process flag; inaccessible is unknown, never safe."""
    if os.name != 'nt' or pid <= 0:
        return None
    try:
        import ctypes
        from ctypes import wintypes
        kernel=ctypes.WinDLL('kernel32',use_last_error=True)
        kernel.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
        kernel.OpenProcess.restype=wintypes.HANDLE
        kernel.CloseHandle.argtypes=[wintypes.HANDLE]
        kernel.CloseHandle.restype=wintypes.BOOL
        query=kernel.IsProcessCritical
        query.argtypes=[wintypes.HANDLE,ctypes.POINTER(wintypes.BOOL)]
        query.restype=wintypes.BOOL
        handle=kernel.OpenProcess(0x1000,False,pid)
        if not handle: return None
        try:
            critical=wintypes.BOOL()
            if not query(handle,ctypes.byref(critical)): return None
            return bool(critical.value)
        finally:
            kernel.CloseHandle(handle)
    except (AttributeError,OSError,ValueError):
        return None


def classify_processes(rows, critical_fn=windows_critical, *, limit=2048):
    result=[]
    for i,process in enumerate(rows):
        critical=critical_fn(process.pid) if i<limit else None
        if critical is True:
            process=replace(process,importance='Critique confirmé (API Windows)')
        elif critical is False:
            process=replace(process,importance='Non critique selon API (pas un avis de sécurité)')
        result.append(process)
    return result


def enrich_processes(rows,rules,*,probe=None,limit=256,budget=.5,clock=time.monotonic):
    """Best effort, fixed count and cooperative time budget, no history writes."""
    if probe is None:
        from orbit.collectors.process_metrics import read as probe
    if limit<0 or budget<0: raise ValueError('Budget de lecture invalide.')
    deadline=clock()+budget; out=[]
    for i,process in enumerate(rows):
        metrics=None
        if i<limit and clock()<deadline:
            metrics=probe(process.pid,process.name,rules)
        if metrics is not None:
            process=replace(process,cpu_seconds=metrics.cpu_seconds,read_bytes=metrics.read_bytes,write_bytes=metrics.write_bytes,age_seconds=metrics.age_seconds)
        out.append(process)
    return out


def process_snapshot(rules):
    if os.name!='nt': raise RuntimeError('Cette vue nécessite Windows.')
    # Local tasklist, no /v (titles/usernames), /svc, /s or arbitrary arguments.
    import ctypes
    buf=ctypes.create_unicode_buffer(32768)
    length=ctypes.windll.kernel32.GetSystemDirectoryW(buf,len(buf))
    if not 0<length<len(buf): raise RuntimeError('Répertoire système Windows indisponible.')
    exe=Path(buf.value)/'tasklist.exe'
    if not sources.local_path_candidate(exe): raise RuntimeError('Outil Windows local indisponible.')
    result=subprocess.run([str(exe),'/FO','CSV','/NH'],capture_output=True,timeout=10,
                          creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),check=True)
    rows=parse_tasklist(result.stdout.decode('oem',errors='replace'),rules)
    if not rows: raise RuntimeError('Aucun processus lisible dans la réponse de Windows.')
    rows=enrich_processes(classify_processes(rows),rules)
    from orbit.collectors import process_tree
    return process_tree.attach(rows,process_tree.snapshot(),rules) if not rules.folders else rows
