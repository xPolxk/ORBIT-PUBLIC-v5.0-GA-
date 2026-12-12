"""Collecte prudente des traces d'activité disponibles sous Windows.

Sources actives :
1. Raccourcis récents (.lnk) : chemin de cible et date de modification du
   raccourci. Cette date n'est pas l'heure certaine d'ouverture ; fiabilité
   moyenne au mieux.
2. Registre RecentDocs : nom seul dans de nombreux cas ; la date de clé est
   commune aux entrées et ne date pas individuellement chaque élément.
   Les références sont conservées sans date individuelle, sans simuler une chronologie.

Jump Lists : import suspendu en v2.1. Les horodatages du Shell Link décrivent
les métadonnées de la cible, pas la date d'utilisation de l'entrée. Le parseur
Shell Link est conservé pour les tests, mais aucune ligne Jump List n'est
importée sans horodatage d'activité validé.

Les erreurs de lecture sont consignées dans un journal tournant. Les sources
sont lues sans modifier les fichiers Windows d'origine.
"""

import os
import ntpath
from itertools import islice
from dataclasses import dataclass
import struct
import stat
import hashlib
import sqlite3
import time
from orbit.core import com_lane
from orbit.core.db import connection
from orbit.core.privacy import Rules
import logging
from logging.handlers import RotatingFileHandler
try:
    import winreg
except ImportError:  # permet les tests unitaires hors Windows
    winreg = None
from pathlib import Path
from datetime import datetime, timedelta, timezone

try:
    import win32com.client
    HAS_WIN32COM = True
except ImportError:
    HAS_WIN32COM = False




# --------------------------------------------------------------------------
# Constantes partagées (catégories, fiabilité, chemins Windows)
# --------------------------------------------------------------------------

EXCLUSIONS = Rules()

REL_HIGH = "Élevée"
REL_MEDIUM = "Moyenne"
REL_LOW = "Faible"

CAT_FILE_OPENED = "Fichier référencé"
CAT_FOLDER = "Dossier référencé"
CAT_APP = "Exécutable référencé"
CAT_REFERENCE = "Référence récente"
CAT_MODIFIED = "Fichier modifié"  # conservé pour compatibilité avec les anciennes bases

EXE_EXTS = {"EXE", "COM", "BAT", "CMD", "MSI", "MSC", "SCR"}

# Journal local tournant : les erreurs de lecture restent visibles sans bloquer l'application.
_LOG_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "WindowsActivityExplorer"
logger = logging.getLogger("WindowsActivityExplorer.sources")
if not logger.handlers:
    try:
        _LOG_DIR.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(_LOG_DIR / "activity.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
    except OSError:
        logger.addHandler(logging.NullHandler())

SRC_RECENT_LNK = "Raccourci récent (.lnk)"
SRC_RECENTDOCS = "Registre RecentDocs"
SRC_JUMPLIST = "Jump List"

RECENT_DIR = Path(os.environ.get("APPDATA", str(Path.home()))) / "Microsoft" / "Windows" / "Recent"
JUMPLIST_DIR = RECENT_DIR / "AutomaticDestinations"
REG_RECENTDOCS_PATH = r"Software\Microsoft\Windows\CurrentVersion\Explorer\RecentDocs"

FILETIME_EPOCH_DIFF = 116444736000000000  # 100ns entre 1601-01-01 et 1970-01-01

_INSERT_SQL = (
    "INSERT INTO events"
    "(shortcut_path,target_path,display_name,event_time,source,reliability,category,note)"
    " VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(shortcut_path,event_time,source) DO NOTHING"
)


@dataclass
class ScanReport:
    source: str
    state: str = "En cours"
    found: int = 0
    inserted: int = 0
    errors: int = 0
    unresolved: int = 0
    detail: str = ""


LAST_REPORTS = {}


def start_report(source):
    report = ScanReport(source)
    LAST_REPORTS[source] = report
    return report


def recent_directory():
    """Demande le vrai dossier Recent au Shell (redirection comprise)."""
    if os.name == "nt":
        try:
            import ctypes
            buf = ctypes.create_unicode_buffer(32768)
            # CSIDL_RECENT = 0x0008, SHGFP_TYPE_CURRENT = 0 ; pas de création.
            result = ctypes.windll.shell32.SHGetFolderPathW(None, 0x0008, None, 0, buf)
            if result == 0 and buf.value:
                return Path(buf.value)
            logger.warning("SHGetFolderPathW Recent : HRESULT %s", result)
        except Exception:
            logger.exception("Impossible de résoudre le dossier Recent via le Shell")
    return RECENT_DIR


def local_path_candidate(path):
    """Reject UNC/device namespaces and unknown/remote drive types before I/O.

    This is not a guarantee against reparse points or cloud placeholders.
    """
    value = str(path).replace('/', '\\')
    if value.startswith('\\\\'):
        return False
    if os.name != 'nt':
        return True  # synthetic local fixtures on Linux
    drive, tail = ntpath.splitdrive(value)
    if len(drive) != 2 or drive[1] != ':' or not tail.startswith('\\'):
        return False
    try:
        import ctypes
        return ctypes.windll.kernel32.GetDriveTypeW(drive + '\\') in (2, 3, 5, 6)
    except Exception:
        return False


def local_non_redirected_path(path, *, missing_ok=False):
    """Best-effort lexical/metadata guard before implicit source/target reads.

    Check ancestors from root to leaf, without resolving symlinks. Reject
    reparse points, offline/cloud placeholders and ambiguous parent traversal.
    This is not a guarantee against a concurrent replacement (TOCTOU).
    """
    if not local_path_candidate(path):
        return False
    if '..' in str(path).replace('\\','/').split('/'):
        return False
    try:
        p=Path(os.path.abspath(os.fspath(path)))
        for item in reversed((p,*p.parents)):
            try:
                info=item.lstat()
            except FileNotFoundError:
                return missing_ok
            # FILE_ATTRIBUTE_REPARSE_POINT, OFFLINE, RECALL_ON_OPEN,
            # RECALL_ON_DATA_ACCESS. Do not hydrate cloud targets.
            if stat.S_ISLNK(info.st_mode) or getattr(info,'st_file_attributes',0)&0x00441400:
                return False
        return True
    except (OSError,ValueError):
        return False


def watched_directories():
    directory = recent_directory()
    return [str(directory)] if local_non_redirected_path(directory) and directory.is_dir() else []


# --------------------------------------------------------------------------
# Classification commune : à partir d'un chemin cible connu, détermine la
# catégorie la plus honnête possible sans jamais inventer une certitude.
# --------------------------------------------------------------------------

def classify_entry(target_path, event_time, exists_on_disk):
    """Retourne (categorie, note_optionnelle) pour une entrée avec chemin connu."""
    if not target_path:
        return CAT_REFERENCE, "Nom seul : cette source ne fournit pas le chemin complet."

    ext = Path(target_path).suffix.lstrip(".").upper()

    if not exists_on_disk:
        note = "Cible non trouvée lors de la vérification (cause inconnue)."
        if ext in EXE_EXTS:
            return CAT_APP, note + " Extension exécutable : cela ne prouve pas son lancement."
        return CAT_FILE_OPENED, note

    try:
        if Path(target_path).is_dir():
            return CAT_FOLDER, None
    except OSError:
        pass

    if ext in EXE_EXTS:
        return CAT_APP, "Fichier exécutable référencé : sa présence dans les éléments récents ne prouve pas son exécution."

    return CAT_FILE_OPENED, None


# --------------------------------------------------------------------------
# Source 1 — Raccourcis récents (.lnk)
# --------------------------------------------------------------------------

def _valid_link(data):
    # Header + LinkCLSID officiel (00021401-0000-0000-C000-000000000046).
    return (len(data) >= 76 and data[:4] == b"\x4c\x00\x00\x00"
            and data[4:20] == bytes.fromhex("0114020000000000c000000000000046"))


def _absolute_target(value):
    if not isinstance(value, str) or not value or "\x00" in value:
        return ""
    drive, tail = ntpath.splitdrive(value)
    return value if drive and tail.startswith(("\\", "/")) else ""


def scan_recent_lnk(db_path):
    report = start_report(SRC_RECENT_LNK)
    directory = recent_directory()
    report.detail = f"Dossier : {directory}"
    if not local_non_redirected_path(directory):
        report.state = "Dossier Recent non vérifié (réseau, redirection ou type de disque inconnu)"
        return 0
    if not directory.is_dir():
        report.state = "Dossier absent ou inaccessible"
        logger.warning("Dossier Recent absent ou inaccessible : %s", directory)
        return 0
    # iterdir lève une erreur d'accès plutôt que d'ignorer le dossier.
    links = sorted((p for p in directory.iterdir() if p.suffix.lower() == ".lnk"), key=lambda p: p.name.casefold())
    report.found = len(links)
    if not links:
        report.state = "Aucun raccourci présent"
        logger.info("Aucun .lnk dans %s", directory)
        return 0
    # SQLite's existing unique identity is also a cache. Stat outside the
    # transaction; a cleared/replaced database naturally invalidates it.
    candidates = []
    for p in links:
        try:
            if not local_non_redirected_path(p):
                report.errors += 1
                continue
            candidates.append((p,p.stat().st_mtime))
        except OSError:
            report.errors += 1
            logger.exception('Date de raccourci illisible : %s', p)
    fresh=[]
    with connection(db_path,readonly=True,timeout=1) as con:
        for p,stamp in candidates:
            old=con.execute('SELECT target_path FROM events WHERE shortcut_path=? AND event_time=? AND source=?',
                            (str(p),stamp,SRC_RECENT_LNK)).fetchone()
            if old is None:
                fresh.append((p,stamp))
            elif old[0] is None:
                report.unresolved += 1
    if not fresh:
        report.state='Partiel' if report.errors else 'OK'
        report.detail += ' | références déjà présentes ; aucune relecture COM'
        return 0
    # Bound total COM wait per scan. Binary parsing remains the fallback.
    com_deadline = time.monotonic() + 2.0
    report.detail += " | COM borné (2 s par scan) ; lecture binaire de secours"
    rows = []
    for p, stamp in fresh:
        try:
            target = ""
            if HAS_WIN32COM:
                result = com_lane.resolve_shortcut(p, min(.5, max(0, com_deadline-time.monotonic())))
                if result.state == 'ok':
                    target = _absolute_target(result.value)
                elif result.state in ('busy','timeout','error'):
                    report.errors += 1
            fallback = not target
            if fallback:
                with p.open("rb") as f:
                    data = f.read(2_000_001)
                if len(data) > 2_000_000 or not _valid_link(data):
                    raise ValueError("Raccourci invalide ou trop volumineux")
                target = _absolute_target(parse_shell_link(data).get("local_base_path"))
            source_note = "Date de modification du raccourci (.lnk), pas l'heure certaine d'ouverture."
            if EXCLUSIONS.excludes(target, p.stem):
                continue
            if target:
                if fallback:
                    source_note += " Chemin issu de la lecture partielle LinkInfo ; peut être incomplet."
                if local_non_redirected_path(target,missing_ok=True):
                    exists = os.path.exists(target)
                    category, note = classify_entry(target, stamp, exists)
                    reliability = REL_MEDIUM if exists and not fallback else REL_LOW
                else:
                    category = CAT_APP if ntpath.splitext(target)[1].lstrip('.').upper() in EXE_EXTS else CAT_REFERENCE
                    note = "Cible non vérifiée (réseau, redirection, espace de noms spécial ou disque inconnu)."
                    reliability = REL_LOW
                name = ntpath.basename(target.rstrip("\\/")) or target
            else:
                # La trace existe même si la cible n'est pas résoluble.
                report.unresolved += 1
                category, reliability = CAT_REFERENCE, REL_LOW
                name = p.stem
                note = "Nom du raccourci seul : cible non résolue, chemin inconnu."
            note = f"{note} {source_note}" if note else source_note
            rows.append((str(p), target or None, name, stamp,
                SRC_RECENT_LNK, reliability, category, note))
        except sqlite3.Error:
            raise
        except Exception:
            report.errors += 1
            logger.exception("Échec lecture raccourci récent : %s", p)
    with connection(db_path,existing=True) as con:
        for row in rows:
            report.inserted += con.execute(_INSERT_SQL, row).rowcount
    report.state = "Partiel" if report.errors else "OK"
    logger.info("Recent : %s", report)
    return report.inserted


# --------------------------------------------------------------------------
# Source 2 — Registre RecentDocs (nom seul, fiabilité faible, assumée)
# --------------------------------------------------------------------------

def _parse_mru_name(data: bytes) -> str:
    """Extrait le nom UTF-16 en tête d'une valeur MRU (jusqu'au double octet nul aligné)."""
    i = 0
    while i + 1 < len(data):
        if data[i] == 0 and data[i + 1] == 0:
            break
        i += 2
    try:
        return data[:i].decode("utf-16-le", errors="ignore")
    except Exception:
        return ""


def _decode_mru_list_ex(raw: bytes) -> list:
    """Décode MRUListEx (entiers little-endian 32 bits, terminé par -1)."""
    order = []
    for i in range(0, len(raw) - 3, 4):
        (val,) = struct.unpack_from("<i", raw, i)
        if val == -1:
            break
        order.append(val)
    return order


def _read_mru_list_ex(key) -> list:
    try:
        raw, _ = winreg.QueryValueEx(key, "MRUListEx")
    except FileNotFoundError:
        return []
    except OSError:
        logger.exception("Lecture MRUListEx impossible")
        return []
    return _decode_mru_list_ex(raw) if isinstance(raw, bytes) else []


def _key_last_write_time(key) -> float:
    try:
        _, _, last_modified = winreg.QueryInfoKey(key)
        if last_modified:
            return (last_modified - FILETIME_EPOCH_DIFF) / 10_000_000
    except OSError:
        logger.exception("Impossible de lire la date de modification de la clé RecentDocs")
    return 0  # date inconnue : ne jamais fabriquer un horodatage courant


def scan_recentdocs_registry(db_path):
    report = start_report(SRC_RECENTDOCS)
    if winreg is None:
        report.state = "Registre indisponible"
        return 0
    inserted = 0
    try:
        root = winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_RECENTDOCS_PATH)
    except FileNotFoundError:
        report.state = "Clé RecentDocs absente"
        return 0
    except OSError:
        report.state = "Accès RecentDocs refusé ou impossible"
        report.errors += 1
        logger.exception("Accès RecentDocs impossible")
        return 0

    candidates=[]
    with root:

        def scan_one_key(key, label):
            stamp = 0  # aucun horodatage individuel fourni
            order = _read_mru_list_ex(key)
            if not order and hasattr(winreg, "EnumValue"):
                # MRUListEx peut être absent ; ne lire alors que les valeurs numériques.
                for i in range(winreg.QueryInfoKey(key)[1]):
                    try:
                        name, _, _ = winreg.EnumValue(key, i)
                        if name.isdecimal():
                            order.append(int(name))
                    except OSError:
                        report.errors += 1
                        logger.exception("Énumération RecentDocs impossible : %s", label)
            for idx in order:
                try:
                    raw, _ = winreg.QueryValueEx(key, str(idx))
                except FileNotFoundError:
                    continue
                except OSError:
                    report.errors += 1
                    logger.exception("Lecture valeur RecentDocs impossible : %s/%s", label, idx)
                    continue
                name = _parse_mru_name(raw) if isinstance(raw, bytes) else ""
                if not name:
                    continue
                report.found += 1
                if EXCLUSIONS.excludes(name=name):
                    continue
                candidates.append((label,name,stamp))

        scan_one_key(root, "root")
        for i in range(winreg.QueryInfoKey(root)[0]):
            try:
                sub_name = winreg.EnumKey(root, i)
                with winreg.OpenKey(root, sub_name) as subkey:
                    scan_one_key(subkey, sub_name)
            except OSError:
                report.errors += 1
                logger.exception("Lecture sous-clé RecentDocs impossible (index %s)", i)
    # All registry handles are closed before starting a write transaction.
    with connection(db_path,existing=True) as con:
        con.execute('BEGIN IMMEDIATE')
        for label,name,stamp in candidates:
            fingerprint = hashlib.sha256(name.casefold().encode("utf-8")).hexdigest()
            key_id = f"recentdocs:{label}:{fingerprint}"
            if con.execute("SELECT 1 FROM events WHERE source=? AND display_name=? AND substr(shortcut_path,1,?)=?",
                           (SRC_RECENTDOCS, name, len(f"recentdocs:{label}:"), f"recentdocs:{label}:")).fetchone():
                continue
            category = CAT_FOLDER if label == "Folder" else CAT_REFERENCE
            note = ("Nom de fichier seul : RecentDocs ne fournit pas le chemin complet. "
                    "Date individuelle inconnue ; la clé ne permet pas de dater cette référence.")
            inserted += con.execute(_INSERT_SQL,
                (key_id, None, name, stamp, SRC_RECENTDOCS, REL_LOW, category, note)).rowcount
    report.inserted = inserted
    report.state = "Partiel" if report.errors else ("OK" if report.found else "Aucune référence lisible")
    logger.info("RecentDocs : %s", report)
    return inserted


# --------------------------------------------------------------------------
# Source 3 — Jump Lists : on ne décode QUE les flux "lien Shell" individuels
# (format officiel [MS-SHLLINK]), jamais le flux "DestList" (non documenté
# officiellement, variable selon les versions de Windows).
# --------------------------------------------------------------------------

def _filetime_to_unix(ft: int):
    if not ft:
        return None
    try:
        dt = datetime(1601, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=ft / 10)
        return dt.timestamp()
    except Exception:
        return None


def parse_shell_link(data: bytes) -> dict:
    """Décode l'en-tête [MS-SHLLINK] + LinkInfo.LocalBasePath d'un lien Shell brut.

    Retourne un dict avec creation_time/access_time/write_time (timestamps
    Unix ou None) et local_base_path (str ou None). Toute anomalie binaire
    retourne simplement des champs à None plutôt que de lever une exception
    ou de deviner une valeur.
    """
    result = {"creation_time": None, "access_time": None, "write_time": None, "local_base_path": None}
    if len(data) < 76:
        return result
    try:
        header_size, = struct.unpack_from("<I", data, 0)
        if header_size != 0x4C:
            return result
        flags, = struct.unpack_from("<I", data, 20)
        creation_ft, = struct.unpack_from("<Q", data, 28)
        access_ft, = struct.unpack_from("<Q", data, 36)
        write_ft, = struct.unpack_from("<Q", data, 44)
    except struct.error:
        return result

    result["creation_time"] = _filetime_to_unix(creation_ft)
    result["access_time"] = _filetime_to_unix(access_ft)
    result["write_time"] = _filetime_to_unix(write_ft)

    HAS_IDLIST = 0x1
    HAS_LINKINFO = 0x2
    offset = 76

    try:
        if flags & HAS_IDLIST:
            if offset + 2 > len(data):
                return result
            idlist_size, = struct.unpack_from("<H", data, offset)
            offset += 2 + idlist_size
            if offset > len(data):
                return result

        if (flags & HAS_LINKINFO) and offset + 28 <= len(data):
            li_start = offset
            li_size, = struct.unpack_from("<I", data, li_start)
            li_header_size, = struct.unpack_from("<I", data, li_start + 4)
            if li_size < 28 or li_start + li_size > len(data) or li_header_size < 28 or li_header_size > li_size:
                return result
            li_flags, = struct.unpack_from("<I", data, li_start + 8)
            local_base_offset, = struct.unpack_from("<I", data, li_start + 16)
            local_base_offset_unicode = 0
            if li_header_size >= 0x24 and li_start + 32 <= len(data):
                local_base_offset_unicode, = struct.unpack_from("<I", data, li_start + 28)

            if local_base_offset_unicode:
                if local_base_offset_unicode >= li_size:
                    return result
                start = li_start + local_base_offset_unicode
                i = start
                while i + 1 < li_start + li_size and not (data[i] == 0 and data[i + 1] == 0):
                    i += 2
                if i + 1 < li_start + li_size and start < i:
                    result["local_base_path"] = data[start:i].decode("utf-16-le", errors="ignore") or None
            elif (li_flags & 0x1) and local_base_offset:
                if local_base_offset >= li_size:
                    return result
                start = li_start + local_base_offset
                end = data.find(b"\x00", start, li_start + li_size)
                if end != -1 and start < len(data):
                    raw = data[start:end]
                    try:
                        result["local_base_path"] = raw.decode("mbcs")
                    except (LookupError, UnicodeDecodeError):
                        result["local_base_path"] = raw.decode("latin-1", errors="ignore") or None
    except (struct.error, IndexError):
        pass

    return result


_JUMPLISTS_SUSPENDED_LOGGED = False


def scan_jumplists(db_path):
    """Les Jump Lists sont volontairement suspendues.

    Les dates CreationTime/AccessTime/WriteTime du Shell Link décrivent les
    métadonnées de la cible, pas la date d'utilisation de l'entrée Jump List.
    Sans horodatage d'activité fiable extrait de DestList, aucune ligne datée
    n'est importée. Le parseur reste disponible pour les tests binaires.
    """
    global _JUMPLISTS_SUSPENDED_LOGGED
    report = start_report(SRC_JUMPLIST)
    report.state = "Suspendu : horodatage non validé"
    if not _JUMPLISTS_SUSPENDED_LOGGED:
        logger.info("Scan Jump Lists ignoré : horodatage d'utilisation non établi (DestList non décodé).")
        _JUMPLISTS_SUSPENDED_LOGGED = True
    return 0


# --------------------------------------------------------------------------
# Orchestration : chaque source est isolée, une source qui échoue n'empêche
# jamais les deux autres de fonctionner.
# --------------------------------------------------------------------------

def run_scan(fn, db_path):
    labels = {"scan_recent_lnk": SRC_RECENT_LNK, "scan_recentdocs_registry": SRC_RECENTDOCS,
              "scan_jumplists": SRC_JUMPLIST}
    try:
        return fn(db_path)
    except Exception:
        label = labels.get(fn.__name__, fn.__name__)
        report = LAST_REPORTS.get(label) or start_report(label)
        report.state = "ÉCHEC (voir activity.log)"
        report.inserted = 0  # transaction annulée si erreur SQLite
        report.errors += 1
        logger.exception("Échec du scan de la source %s", fn.__name__)
        return 0


def run_all_scans(db_path):
    return sum(run_scan(fn, db_path) for fn in (scan_recent_lnk, scan_recentdocs_registry, scan_jumplists))


def recent_setting_status():
    """Lecture seule du réglage d'affichage des éléments récents (pas une preuve de collecte)."""
    if winreg is None:
        return "Réglage Windows des éléments récents : indisponible."
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\Advanced", 0, winreg.KEY_READ) as key:
            value, _ = winreg.QueryValueEx(key, "Start_TrackDocs")
        if value == 0:
            return "Affichage des éléments récents Windows désactivé (Start_TrackDocs=0). Vérifier Paramètres > Personnalisation > Démarrer."
        if value == 1:
            return "Affichage des éléments récents Windows activé (Start_TrackDocs=1). Cela ne garantit pas la création de raccourcis."
        return "Réglage Windows des éléments récents : valeur inattendue."
    except FileNotFoundError:
        return "Réglage Windows des éléments récents : non renseigné (état effectif inconnu)."
    except OSError:
        return "Réglage Windows des éléments récents : lecture impossible."


INVENTORY_LIMIT = 5000


def _inventory_entries(directory):
    # No recursive traversal and bounded number of directory entries. Metadata
    # I/O can still block on a defective local disk; do not claim a hard timeout.
    entries = list(islice(directory.iterdir(), INVENTORY_LIMIT + 1))
    return entries[:INVENTORY_LIMIT], len(entries) > INVENTORY_LIMIT


def recent_inventory():
    """Read-only bounded inventory; no filenames are included in output."""
    directory = recent_directory()
    if not local_non_redirected_path(directory):
        return "Inventaire Recent : dossier réseau, redirigé ou disque inconnu, non parcouru."
    try:
        entries, limited = _inventory_entries(directory)
    except OSError as exc:
        return f"Inventaire Recent : inaccessible ({type(exc).__name__})."
    links = [p for p in entries if p.suffix.casefold() == '.lnk']
    stamps = []
    errors = 0
    for p in links:
        try:
            if not local_non_redirected_path(p):
                errors += 1
                continue
            info = p.stat()
            if not stat.S_ISREG(info.st_mode):
                errors += 1
                continue
            # Validate representability before storing any timestamp.
            datetime.fromtimestamp(info.st_mtime)
            stamps.append(info.st_mtime)
        except (OSError, ValueError, OverflowError):
            errors += 1
    dates = (f"{datetime.fromtimestamp(min(stamps)):%Y-%m-%d %H:%M} → {datetime.fromtimestamp(max(stamps)):%Y-%m-%d %H:%M}"
             if stamps else "inconnues")
    try:
        jump_dir = directory/'AutomaticDestinations'
        if local_non_redirected_path(jump_dir):
            jumps, jump_limited = _inventory_entries(jump_dir)
            jump_count = str(sum(p.suffix.casefold() == '.automaticdestinations-ms' for p in jumps))
            if jump_limited: jump_count += ' (partiel)'
        else: jump_count = 'indisponible'
    except OSError:
        jump_count = 'indisponible'
    return (f"Inventaire Recent : {len(entries)} éléments, {len(links)} raccourcis .lnk, {errors} dates illisibles. "
            + ('Inventaire partiel : limite de parcours atteinte. ' if limited else '') +
            f"Modifications des raccourcis : {dates}. AutomaticDestinations : {jump_count} (comptage uniquement).")


def recent_policy_status():
    lines = []
    for name in ('ClearRecentDocsOnExit', 'NoRecentDocsHistory'):
        for hive_name in ('HKEY_CURRENT_USER', 'HKEY_LOCAL_MACHINE'):
            value = 'inconnu'
            if winreg is not None:
                try:
                    with winreg.OpenKey(getattr(winreg,hive_name), r'Software\Microsoft\Windows\CurrentVersion\Policies\Explorer', 0, winreg.KEY_READ) as key:
                        value, _ = winreg.QueryValueEx(key,name)
                except FileNotFoundError:
                    value = 'non renseigné'
                except (OSError, AttributeError):
                    value = 'lecture indisponible'
            lines.append(f'{hive_name} / {name} : {value}')
    return '\n'.join(lines)


def diagnostic_text(db_path):
    lines = ["Dernière collecte — compteurs par source", ""]
    for label in (SRC_RECENT_LNK, SRC_RECENTDOCS, SRC_JUMPLIST):
        r = LAST_REPORTS.get(label)
        if r is None:
            lines.append(f"{label} : non testé")
            continue
        lines.append(f"{label} : {r.state}")
        lines.append(f"  Détectées : {r.found} | Nouvelles : {r.inserted} | Erreurs : {r.errors} | Cibles inconnues : {r.unresolved}")
        if r.detail:
            lines.append(r.detail)
    lines.append("\n" + recent_setting_status())
    lines.append(recent_inventory())
    lines.append(recent_policy_status())
    lines.append("RecentDocs ne date pas chaque entrée et ne révèle pas chaque réouverture.")
    lines.append(f"\nBase utilisée : {db_path}")
    try:
        with connection(db_path,readonly=True,timeout=1) as con:
            rows = con.execute("SELECT source, COUNT(*) FROM events GROUP BY source ORDER BY source").fetchall()
        lines.append(f"Total en base : {sum(n for _, n in rows)}")
        lines.extend(f"  {src} : {n}" for src, n in rows)
    except Exception:
        logger.exception("Diagnostic : lecture de la base impossible")
        lines.append("Lecture de la base impossible (voir journal).")
    lines.append(f"\nJournal : {_LOG_DIR / 'activity.log'}")
    lines.append("\nSi aucune trace : Win+R → shell:recent. Vérifier également l'option des éléments récemment ouverts dans les paramètres de démarrage Windows.")
    return "\n".join(lines)
