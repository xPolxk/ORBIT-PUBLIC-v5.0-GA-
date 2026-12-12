"""Stockage et migrations SQLite, indépendant de Qt."""
import os
import sys
import json
import uuid
import shutil
import ntpath
import time
import stat
import sqlite3
from pathlib import Path
from orbit.core.db import connection
from orbit.core.atomic_file import atomic_text
from orbit.core.analytics import ensure_schema
from orbit.collectors import sources

# Historical directory name is a data compatibility contract; never rename without migration.
DATA_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "WindowsActivityExplorer"
CONFIG_PATH = DATA_DIR / "settings.json"
DB_PATH = DATA_DIR / "activity.db"
SCHEMA_VERSION = 1
MAX_MIGRATION_BACKUPS = 2
MIGRATION_FREE_MARGIN = 16 * 1024 * 1024

def program_directory():
    # The modular frozen bootstrap lives one directory below the portable root.
    # Only that explicit, structurally checked layout can widen the exclusion.
    if getattr(sys, 'frozen', False):
        exe_dir = Path(sys.executable).resolve().parent
        if (exe_dir.name == 'ORBIT_RUNTIME' and
                getattr(sys, '_orbit_program_root', None) == str(exe_dir.parent)):
            return exe_dir.parent
        return exe_dir
    return Path(__file__).resolve().parents[2]


def read_privacy_rules():
    path = DATA_DIR / 'exclusions.txt'
    try:
        return path.read_text(encoding='utf-8')
    except FileNotFoundError:
        return ''


def save_privacy_rules(text):
    # Validate before writing; no modification of existing history.
    rules = sources.Rules.parse(text)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    path = DATA_DIR / 'exclusions.txt'
    atomic_text(path, text)
    sources.EXCLUSIONS = rules


def read_idle_minutes():
    try:
        value=int((DATA_DIR/'idle_minutes.txt').read_text(encoding='utf-8'))
    except FileNotFoundError:
        return 0
    if not 0<=value<=60:
        raise ValueError('Seuil d’inactivité invalide (0 à 60 min).')
    return value


def save_idle_minutes(value):
    if type(value) is not int or not 0<=value<=60:
        raise ValueError('Seuil d’inactivité invalide.')
    DATA_DIR.mkdir(parents=True,exist_ok=True)
    atomic_text(DATA_DIR/'idle_minutes.txt', str(value))


def load_storage_path():
    global DB_PATH
    try:
        if CONFIG_PATH.exists():
            cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            candidate = Path(cfg.get("db_path", ""))
            if candidate.name != "activity.db" or not candidate.is_absolute():
                raise ValueError("Chemin de base invalide dans settings.json")
            if not candidate.is_file():
                raise FileNotFoundError(f"Stockage configuré inaccessible : {candidate}. Reconnectez le disque ou vérifiez settings.json.")
            DB_PATH = candidate
            return candidate
    except Exception:
        sources.logger.exception("Impossible de lire la configuration de stockage")
        raise


def copy_sqlite(source, destination, *, stall_seconds=15, clock=time.monotonic):
    """Cooperative stall limit, not a hard deadline on native filesystem I/O.

    SQLite backup can otherwise retry BUSY indefinitely. Progress must reach a
    new low-water mark; repeated restarts by an external writer do not reset it.
    A failure leaves the caller's exclusive destination unpublished.
    """
    if stall_seconds <= 0:
        raise ValueError('Délai de copie invalide.')
    best = None
    last = clock()
    def progress(status, remaining, total):
        nonlocal best,last
        now = clock()
        if status == sqlite3.SQLITE_DONE:  # finished, even if a final step was slow
            return
        if status == sqlite3.SQLITE_OK and (best is None or remaining < best):
            best,last=remaining,now
        elif now-last >= stall_seconds:
            raise TimeoutError('Copie SQLite sans progrès ; réessayez après libération de la base.')
    source.backup(destination,pages=256,progress=progress,sleep=.1)


def save_storage_path(path):
    global DB_PATH
    new_dir = (Path(path) / "WindowsActivityExplorer").resolve()
    program_dir = program_directory()
    if new_dir == program_dir or program_dir in new_dir.parents:
        raise ValueError("Choisissez un emplacement hors du dossier du programme.")
    new_db = new_dir / "activity.db"
    if DB_PATH.resolve() == new_db.resolve():
        return DB_PATH
    new_dir.mkdir(parents=True, exist_ok=True)
    if new_db.exists():
        raise FileExistsError(f"Une base existe déjà ici : {new_db}")
    # Copie cohérente SQLite, y compris si un journal WAL est présent.
    if not DB_PATH.is_file():
        raise FileNotFoundError(f"Base source inaccessible : {DB_PATH}")
    # Création exclusive : ne jamais écraser une base existante.
    with new_db.open("xb"):
        pass
    try:
        with connection(DB_PATH,readonly=True) as old, connection(new_db,existing=True) as new:
            copy_sqlite(old,new)
            new.execute('PRAGMA journal_mode=DELETE')
            if new.execute('PRAGMA quick_check').fetchall()!=[('ok',)]:
                raise ValueError('Copie de stockage invalide.')
    except Exception:
        sources.logger.exception("Copie SQLite incomplète ; fichier conservé : %s", new_db)
        raise
    # Complete schema validation before publishing either the configuration
    # or the active path. Other read-only lanes may still see the old base.
    ensure_db(new_db)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    atomic_text(CONFIG_PATH, json.dumps({"db_path": str(new_db)}, indent=2))
    DB_PATH = new_db
    return new_db


def backup_to(destination, *, source=None):
    """Copie SQLite cohérente vers un nouveau fichier explicite, sans écrasement."""
    source = Path(DB_PATH if source is None else source)
    destination = Path(destination).resolve()
    if destination.suffix.lower() != '.db':
        raise ValueError('Choisissez un fichier de sauvegarde avec l’extension .db.')
    program_dir = program_directory()
    if program_dir in destination.parents:
        raise ValueError('Choisissez un emplacement hors du dossier du programme.')
    if not source.is_file():
        raise FileNotFoundError(f'Base source inaccessible : {source}')
    # Création exclusive, y compris si destination est un alias de la base.
    with destination.open('xb'):
        pass
    try:
        with connection(source,readonly=True) as old, connection(destination,existing=True) as new:
            copy_sqlite(old,new)
            new.execute('PRAGMA journal_mode=DELETE')
            if new.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
                raise ValueError('Le contrôle d’intégrité de la sauvegarde a échoué.')
    except Exception as exc:
        sources.logger.exception('Sauvegarde incomplète : %s', destination)
        raise RuntimeError(f'Sauvegarde incomplète, ne pas utiliser ce fichier : {destination}') from exc
    return destination


def backup_info(source):
    """Read-only inspection of a chosen independent backup."""
    source=Path(source).resolve(strict=True)
    if not source.is_file():
        raise ValueError('Sauvegarde introuvable.')
    with connection(source,readonly=True,timeout=5) as con:
        if con.execute('PRAGMA quick_check').fetchall()!=[('ok',)]:
            raise ValueError('Sauvegarde corrompue.')
        version=con.execute('PRAGMA user_version').fetchone()[0]
        if version>SCHEMA_VERSION:
            raise ValueError('Cette sauvegarde nécessite une version plus récente.')
        count=con.execute('SELECT count(*) FROM events').fetchone()[0]
        has_usage=con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='usage_spans'").fetchone()
        intervals=con.execute('SELECT count(*) FROM usage_spans').fetchone()[0] if has_usage else 0
        return count, intervals, version


def restore_backup(source, folder):
    """Restore to a new storage directory and switch only after checking it.

    Caller must serialize against collection. Original and chosen backup stay intact.
    """
    global DB_PATH
    source=Path(source).resolve(strict=True)
    backup_info(source)
    new_dir=(Path(folder)/'WindowsActivityExplorer').resolve()
    program=program_directory()
    if new_dir==program or program in new_dir.parents:
        raise ValueError('Choisissez un emplacement hors du programme.')
    new_dir.mkdir(parents=True,exist_ok=True)
    new_db=new_dir/'activity.db'
    with new_db.open('xb'):
        pass
    try:
        with connection(source,readonly=True,timeout=5) as src, connection(new_db,existing=True) as dest:
            copy_sqlite(src,dest)
            dest.execute('PRAGMA journal_mode=DELETE')
        backup_info(new_db)
        ensure_db(new_db)
        DATA_DIR.mkdir(parents=True,exist_ok=True)
        atomic_text(CONFIG_PATH, json.dumps({'db_path':str(new_db)}, indent=2))
    except Exception:
        sources.logger.exception('Restauration interrompue ; copie conservée : %s',new_db)
        raise
    DB_PATH=new_db
    return new_db


def ensure_db(path=None):
    program_dir = program_directory()
    selected = Path(DB_PATH if path is None else path)
    db_dir = selected.resolve().parent
    if db_dir == program_dir or program_dir in db_dir.parents:
        raise ValueError("La base doit rester en dehors du dossier du programme.")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    selected.parent.mkdir(parents=True, exist_ok=True)
    # Keep the no-argument contract for existing standalone validation tools.
    if path is None:
        migrate_db()
    else:
        migrate_db(selected, require_existing=True)


def _backup_before_migration(con, path):
    """Copie cohérente, contrôlée et exclusive avant toute modification."""
    path = Path(path)
    # Le plafond inclut les copies partielles et celles de tentatives précédentes.
    # Ne jamais réutiliser une copie selon la seule taille/date : elles ne
    # prouvent pas l'identité des données (notamment si WAL est utilisé).
    existing = list(path.parent.glob(path.name + f".avant-migration-v{SCHEMA_VERSION}-*.bak"))
    if len(existing) >= MAX_MIGRATION_BACKUPS:
        raise RuntimeError(f"Migration suspendue : {len(existing)} copies de sécurité sont déjà présentes dans {path.parent}. "
                           "Conservez-les, vérifiez-les et déplacez-les manuellement dans un dossier de sauvegarde avant de réessayer. "
                           "Aucune donnée n’a été supprimée.")
    # page_count inclut les pages logiques du WAL ; une marge couvre les écritures annexes.
    size = max(path.stat().st_size, con.execute('PRAGMA page_count').fetchone()[0]
               * con.execute('PRAGMA page_size').fetchone()[0])
    required = size + MIGRATION_FREE_MARGIN
    try:
        free = shutil.disk_usage(path.parent).free
    except OSError as exc:
        raise RuntimeError(f"Impossible de vérifier l’espace disponible dans {path.parent}. Migration annulée.") from exc
    if free < required:
        raise RuntimeError(f"Pas assez d’espace libre pour la copie de migration dans {path.parent} : "
                           f"{required / 1024**2:.1f} Mio nécessaires, {free / 1024**2:.1f} Mio disponibles. "
                           "Libérez de l’espace ou contactez l’assistance. La base n’a pas été modifiée.")
    backup = path.with_name(path.name + f".avant-migration-v{SCHEMA_VERSION}-{uuid.uuid4().hex}.bak")
    try:
        with backup.open('xb'):
            pass
        with connection(backup,existing=True) as dest:
            copy_sqlite(con,dest)
            dest.execute('PRAGMA journal_mode=DELETE')
            if dest.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
                raise RuntimeError('Copie de sécurité invalide.')
    except Exception as exc:
        sources.logger.exception('Copie de migration impossible ou incomplète (conservée si créée) : %s', backup)
        raise RuntimeError(f"Impossible de créer ou vérifier la copie de sécurité dans {path.parent} "
                           f"(environ {required / 1024**2:.1f} Mio libres nécessaires). "
                           "Vérifiez l’espace, les droits ou l’antivirus. La migration est annulée ; "
                           "ne supprimez pas la base ni les copies existantes.") from exc
    sources.logger.info('Copie de sécurité avant migration : %s', backup)
    return backup


def _repair_current_schema(con):
    """Création additive uniquement. L'absence de l'historique est une erreur."""
    cols = {row[1] for row in con.execute('PRAGMA table_info(events)')}
    required = {'id','shortcut_path','target_path','display_name','event_time','source',
                'reliability','category','note','manual_archived'}
    if not required.issubset(cols):
        raise RuntimeError('Table events absente ou incomplète. Historique non remplacé : vérifiez une sauvegarde.')
    usage_exists = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='usage_spans'").fetchone()
    if not usage_exists:
        sources.logger.warning('Table usage_spans absente : recréation vide ; les anciennes durées ne sont pas récupérables par cette réparation.')
    con.execute('CREATE INDEX IF NOT EXISTS idx_events_time ON events(event_time DESC)')
    ensure_schema(con)


def migrate_db(path=None, *, require_existing=False):
    """Migration 0→1 unique ; sauvegarde préalable, transaction et contrôle."""
    path = Path(DB_PATH if path is None else path)
    existing = path.is_file() and path.stat().st_size > 0
    with connection(path,existing=require_existing) as con:
        version = con.execute('PRAGMA user_version').fetchone()[0]
        if version > SCHEMA_VERSION:
            raise RuntimeError('Cette base nécessite une version plus récente d’O.R.B.I.T. Aucune migration effectuée.')
        if version == SCHEMA_VERSION:
            con.execute("BEGIN IMMEDIATE")
            _repair_current_schema(con)
            return
        if existing:
            _backup_before_migration(con, path)
        con.execute('BEGIN IMMEDIATE')
        if con.execute('PRAGMA user_version').fetchone()[0] != version:
            raise RuntimeError('Version de base modifiée simultanément ; migration annulée.')
        con.execute("""
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                shortcut_path TEXT NOT NULL,
                target_path TEXT,
                display_name TEXT,
                event_time REAL NOT NULL,
                source TEXT NOT NULL,
                reliability TEXT,
                category TEXT,
                note TEXT,
                UNIQUE(shortcut_path, event_time, source)
            )
        """)
        con.execute("CREATE INDEX IF NOT EXISTS idx_events_time ON events(event_time DESC)")
        ensure_schema(con)
        cols = {row[1] for row in con.execute("PRAGMA table_info(events)")}
        to_add = [c for c in ("display_name", "reliability", "category", "note") if c not in cols]
        for name in to_add:
            con.execute(f"ALTER TABLE events ADD COLUMN {name} TEXT")
        # Migration additive : les archives automatiques restent une vue temporelle.
        if "manual_archived" not in cols:
            con.execute("ALTER TABLE events ADD COLUMN manual_archived INTEGER NOT NULL DEFAULT 0 CHECK(manual_archived IN (0,1))")
        # Les dates Jump List importées par la v2 provenaient des métadonnées
        # de la cible (pas de l'utilisation). On conserve les lignes mais on
        # invalide leur date plutôt que d'afficher une chronologie trompeuse.
        # Plusieurs traces historiques peuvent partager le même raccourci.
        # Conserver chaque ligne et son ancien horodatage (non probant).
        for rid, key, stamp, source in con.execute(
            "SELECT id, shortcut_path, event_time, source FROM events "
            "WHERE (source LIKE ? OR source=?) AND event_time<>0 ORDER BY id",
            (f"{sources.SRC_JUMPLIST}%", sources.SRC_RECENTDOCS),
        ).fetchall():
            replacement = key
            while con.execute("SELECT 1 FROM events WHERE shortcut_path=? AND event_time=0 AND source=? AND id<>?",
                              (replacement, source, rid)).fetchone():
                replacement += f":legacy:{rid}"
            reason = ("date issue des métadonnées de la cible" if source.startswith(sources.SRC_JUMPLIST)
                      else "date commune à la clé du registre")
            con.execute("UPDATE events SET shortcut_path=?, event_time=0, reliability=?, "
                        "note=TRIM(COALESCE(note,'') || ?) WHERE id=?",
                        (replacement, sources.REL_LOW,
                         f" Ancienne donnée : {reason}, date individuelle inconnue. Valeur brute : {stamp} ; identifiant : {key}.", rid))
        con.execute(
            "UPDATE events SET category=?, note=TRIM(COALESCE(note,'') || ' Ancienne classification : présence récente ne prouvant pas une exécution.') "
            "WHERE category='Application exécutée'",
            (sources.CAT_APP,),
        )
        con.execute(
            "UPDATE events SET category=?, note=TRIM(COALESCE(note,'') || ' Ancienne classification heuristique, non confirmée.') "
            "WHERE category='Fichier modifié'",
            (sources.CAT_REFERENCE,),
        )
        con.execute(
            "UPDATE events SET category=?, note=TRIM(COALESCE(note,'') || ' Catégorie renommée : la source indique une référence récente, pas une preuve d’ouverture.') "
            "WHERE category='Fichier ouvert'",
            (sources.CAT_FILE_OPENED,),
        )
        con.execute(
            "UPDATE events SET category=?, note=TRIM(COALESCE(note,'') || ' Catégorie renommée : présence d’une référence de dossier, pas preuve de consultation.') "
            "WHERE category='Dossier consulté'",
            (sources.CAT_FOLDER,),
        )
        # Répare aussi les anciennes migrations interrompues : une seule fois.
        # Pas de vérification physique de cibles pendant la migration (UNC, lecteurs absents).
        rows = con.execute(
            "SELECT id, target_path FROM events WHERE display_name IS NULL OR category IS NULL"
        ).fetchall()
        for rid, target in rows:
            name = (ntpath.basename(target.rstrip('\\/')) or target) if target else "Élément (v1)"
            category, _ = sources.classify_entry(target, 0, False)
            con.execute(
                "UPDATE events SET display_name=COALESCE(display_name,?), "
                "reliability=COALESCE(reliability,?), category=COALESCE(category,?) WHERE id=?",
                (name, sources.REL_LOW, category, rid),
            )
        if con.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
            raise RuntimeError('Contrôle d’intégrité après migration échoué ; transaction annulée.')
        con.execute(f'PRAGMA user_version={SCHEMA_VERSION}')


def chrome_ignore_before(con):
    # Optional additive policy table. Existing version-1 backups remain readable.
    con.execute('CREATE TABLE IF NOT EXISTS orbit_chrome_policy (id INTEGER PRIMARY KEY CHECK(id=1), ignore_before REAL NOT NULL)')
    row=con.execute('SELECT ignore_before FROM orbit_chrome_policy WHERE id=1').fetchone()
    return row[0] if row is not None else None


def _clear_chrome_progress(con):
    if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='orbit_chrome_progress'").fetchone():
        con.execute('DELETE FROM orbit_chrome_progress')


def offline_browser_cutoffs(con):
    """Independent per-source barriers; only created inside writer transactions."""
    con.execute('CREATE TABLE IF NOT EXISTS orbit_offline_browser_policy (source TEXT PRIMARY KEY, ignore_before REAL NOT NULL)')
    return dict(con.execute('SELECT source,ignore_before FROM orbit_offline_browser_policy'))


def clear_activity(db, *, now=None):
    """Confirmed caller only: history, usage and browser forget barriers are atomic."""
    from orbit.collectors.details import CHROME, EDGE, FIREFOX
    now=time.time() if now is None else now
    with connection(db,existing=True) as con:
        con.execute('PRAGMA secure_delete=ON')
        con.execute('BEGIN IMMEDIATE')
        previous=chrome_ignore_before(con)
        last=con.execute('SELECT MAX(event_time) FROM events WHERE source=?',(CHROME,)).fetchone()[0]
        cutoff=max(now, previous if previous is not None else now, last if last is not None else now)
        con.execute('INSERT INTO orbit_chrome_policy VALUES(1,?) ON CONFLICT(id) DO UPDATE SET ignore_before=excluded.ignore_before',(cutoff,))
        _clear_chrome_progress(con)
        policies=offline_browser_cutoffs(con)
        for source in (EDGE,FIREFOX):
            last=con.execute('SELECT MAX(event_time) FROM events WHERE source=?',(source,)).fetchone()[0]
            cutoff=max(now,policies.get(source,now),last if last is not None else now)
            con.execute('INSERT INTO orbit_offline_browser_policy VALUES(?,?) ON CONFLICT(source) DO UPDATE SET ignore_before=excluded.ignore_before',(source,cutoff))
        con.execute('DELETE FROM events')
        con.execute('DELETE FROM usage_spans')
        con.execute("DELETE FROM sqlite_sequence WHERE name='events'")


def wal_eligible(db):
    """Only the default non-redirected fixed local Windows database is eligible."""
    if os.name != 'nt':
        return False
    try:
        import ctypes
        p=Path(os.path.abspath(os.fspath(db)))
        if p != Path(os.path.abspath(os.fspath(DATA_DIR/'activity.db'))):
            return False
        if str(p).startswith('\\\\') or ctypes.windll.kernel32.GetDriveTypeW(str(p.anchor)) != 3:
            return False
        for item in (p,*p.parents):
            info=item.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info,'st_file_attributes',0)&0x400:
                return False
        return True
    except (OSError,ValueError,AttributeError):
        return False


def configure_wal(db, enabled):
    """Explicit choice, serialized caller. FULL durability; no change to user rows."""
    if enabled and not wal_eligible(db):
        raise ValueError('WAL réservé à la base locale par défaut sur disque fixe non redirigé.')
    if not Path(db).is_file():
        raise FileNotFoundError('Base absente.')
    mode='wal' if enabled else 'delete'
    with connection(db,existing=True,timeout=2) as con:
        actual=con.execute('PRAGMA journal_mode='+mode).fetchone()[0].lower()
        if actual != mode:
            raise RuntimeError('Mode SQLite non modifié : base occupée ou stockage incompatible.')
    return actual


def _chrome_domain_policy(con):
    con.execute('CREATE TABLE IF NOT EXISTS orbit_chrome_domains (domain TEXT PRIMARY KEY, ignore_before REAL NOT NULL)')
    return tuple(con.execute('SELECT domain,ignore_before FROM orbit_chrome_domains'))


def _domain_rows(con, domain):
    from orbit.collectors.details import CHROME, safe_url
    from orbit.core.chrome_sync import domain_excluded
    from urllib.parse import urlsplit
    for id_,url,stamp in con.execute('SELECT id,target_path,event_time FROM events WHERE source=?',(CHROME,)):
        safe=safe_url(url)
        if safe and domain_excluded(urlsplit(safe).hostname,(domain,)):
            yield id_,stamp


def chrome_domain_count(db, domain):
    with connection(db,readonly=True) as con:
        return sum(1 for _ in _domain_rows(con,domain))


def forget_chrome_domain(db, domain, *, now=None):
    """Confirmed caller only. Forget dated history of a domain, not future visits."""
    from orbit.core.chrome_sync import normalize_domains
    if normalize_domains(domain)!=(domain,):
        raise ValueError('Un domaine canonique est requis.')
    now=time.time() if now is None else now
    with connection(db,existing=True) as con:
        con.execute('PRAGMA secure_delete=ON')
        con.execute('BEGIN IMMEDIATE')
        old=dict(_chrome_domain_policy(con)).get(domain,now)
        rows=list(_domain_rows(con,domain))
        cutoff=max(now,old,max((stamp for _,stamp in rows),default=now))
        con.execute('INSERT INTO orbit_chrome_domains VALUES(?,?) ON CONFLICT(domain) DO UPDATE SET ignore_before=excluded.ignore_before',(domain,cutoff))
        con.executemany('DELETE FROM events WHERE id=?',((id_,) for id_,_ in rows))
        return len(rows)


def redact_chrome_history(db):
    """Confirmed caller only. Keep identities, times and archive flags."""
    from orbit.collectors.details import CHROME,CAT_DOWNLOAD,safe_url
    from urllib.parse import urlsplit
    with connection(db,existing=True) as con:
        con.execute('PRAGMA secure_delete=ON')
        con.execute('BEGIN IMMEDIATE')
        rows=con.execute('SELECT id,target_path,display_name,category,note FROM events WHERE source=?',(CHROME,)).fetchall()
        count=0
        for id_,old,name,category,note in rows:
            safe=safe_url(old) or ''
            host=urlsplit(safe).hostname or 'Hôte non validé'
            redacted = ("Téléchargement Chrome ; détails locaux et URL réduits sur demande. Date et provenance conservées."
                        if category==CAT_DOWNLOAD else "Visite Chrome ; ancienne URL réduite à son hôte sur demande. Date et provenance conservées.")
            if (old,name)!=(safe,host) or (category==CAT_DOWNLOAD and note!=redacted):
                con.execute('UPDATE events SET target_path=?,display_name=?,note=? WHERE id=?',(safe,host,redacted,id_))
                count+=1
        return count


def forget_all_chrome(db, *, now=None):
    """Confirmed caller only: keep all other sources and measured durations."""
    from orbit.collectors.details import CHROME
    now=time.time() if now is None else now
    with connection(db,existing=True) as con:
        con.execute('PRAGMA secure_delete=ON')
        con.execute('BEGIN IMMEDIATE')
        previous=chrome_ignore_before(con)
        last=con.execute('SELECT MAX(event_time) FROM events WHERE source=?',(CHROME,)).fetchone()[0]
        cutoff=max(now,previous if previous is not None else now,last if last is not None else now)
        con.execute('INSERT INTO orbit_chrome_policy VALUES(1,?) ON CONFLICT(id) DO UPDATE SET ignore_before=excluded.ignore_before',(cutoff,))
        _clear_chrome_progress(con)
        return con.execute('DELETE FROM events WHERE source=?',(CHROME,)).rowcount
