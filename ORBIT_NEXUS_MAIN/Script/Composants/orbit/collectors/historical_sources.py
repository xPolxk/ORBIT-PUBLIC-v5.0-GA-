"""Voluntary, bounded historical metadata previews. No history writes.
Only explicit HKCU or a user-selected local offline Jump List copy.
Do not resolve recorded references, access their targets or infer execution.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import ntpath
import os
import re
import time
import unicodedata

from orbit.collectors import historical_preview as parser, details, explorer_preview
from orbit.core.native_io import quiet_disk_errors
from orbit.core.volume_probe import probe_path

ROOT = r'Software\Microsoft\Windows\CurrentVersion\Explorer\UserAssist'
MAX_REG_PER_GUID = 1000
MAX_CONTAINER = 32 * 1024 * 1024
MAX_DISPLAY = 200
MAX_REFERENCE = 2048
KNOWN_FOLDER = re.compile(r'^\{[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\}\\(.+)$', re.I)


@dataclass(frozen=True)
class Result:
    source: str
    rows: tuple
    examined: int
    ignored: int
    limited: bool
    unavailable: int = 0


def _allowed(rules):
    # The source owner/aliases cannot be safely reconciled with app or folder
    # exclusions. Refuse BEFORE opening even a registry key or selected file.
    if rules.apps or rules.folders:
        raise ValueError('Aperçu refusé : exclusions actives.')


def _displayable(value):
    return (len(value) <= MAX_REFERENCE and
            not any(unicodedata.category(c) in ('Cc', 'Cf', 'Cs') for c in value))


def _application_reference(value):
    if not _displayable(value): return False
    if probe_path(value) is not None:
        return ntpath.splitext(value)[1].casefold() in ('.exe', '.lnk')
    match = KNOWN_FOLDER.fullmatch(value)
    # Preserve the opaque known-folder reference; never expand it against
    # present-day environment variables or resolve the shortcut.
    return bool(match and probe_path('C:\\'+match[1]) and
                ntpath.splitext(match[1])[1].casefold() in ('.exe', '.lnk'))


def _finish(source, rows, examined, ignored, limited, unavailable=0):
    rows.sort(key=lambda r: (r.metadata_time is not None,
                            r.metadata_time or datetime.min.replace(tzinfo=timezone.utc)), reverse=True)
    return Result(source, tuple(rows[:MAX_DISPLAY]), examined, ignored,
                  limited or bool(unavailable) or len(rows)>MAX_DISPLAY, unavailable)


def _noencrypt(reg):
    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, ROOT+r'\Settings', 0, reg.KEY_READ) as key:
            try: value, kind = reg.QueryValueEx(key, 'NoEncrypt')
            except FileNotFoundError: return False
            if kind != reg.REG_DWORD or type(value) is not int or value != 0:
                return True
    except FileNotFoundError:
        return False
    return False


def userassist(rules, *, registry=None):
    """Current user, two known GUIDs, explicit v5 and ROT13. No expansion.
    Not a consistent registry snapshot: best-effort last-write checks.
    """
    _allowed(rules)
    if registry is None:
        if os.name != 'nt': raise ValueError('Windows requis.')
        import winreg as registry
    reg=registry
    if _noencrypt(reg): raise ValueError('Encodage UserAssist non qualifié.')
    rows=[]; examined=ignored=unavailable=0; limited=False
    deadline=time.monotonic()+3
    for guid in sorted(parser.USERASSIST_GUIDS):
        if time.monotonic()>=deadline:
            limited=True; break
        enumerating=False
        try:
            with reg.OpenKey(reg.HKEY_CURRENT_USER, ROOT+'\\'+guid, 0, reg.KEY_READ) as parent:
                try: version, kind=reg.QueryValueEx(parent,'Version')
                except FileNotFoundError:
                    unavailable+=1; continue
                if kind!=reg.REG_DWORD or type(version) is not int or version!=5:
                    unavailable+=1; continue
                with reg.OpenKey(parent, 'Count', 0, reg.KEY_READ) as key:
                    enumerating=True
                    before=reg.QueryInfoKey(key)
                    count=before[1]
                    if count>MAX_REG_PER_GUID: limited=True
                    for index in range(min(count,MAX_REG_PER_GUID)):
                        if time.monotonic()>=deadline:
                            limited=True; break
                        name, raw, typ=reg.EnumValue(key,index)
                        examined+=1
                        if typ!=reg.REG_BINARY:
                            ignored+=1; continue
                        try: row=parser.userassist_preview(guid,version,name,raw)
                        except ValueError:
                            ignored+=1; continue
                        if not _application_reference(row.reference):
                            ignored+=1; continue
                        rows.append(row)
                    if before!=reg.QueryInfoKey(key) or reg.QueryValueEx(parent,'Version')!=(version,kind):
                        raise ValueError('Source modifiée pendant la lecture.')
        except FileNotFoundError:
            # Missing keys are normal, but losing a key mid-enumeration must
            # not return partially collected rows as though complete.
            if enumerating: raise ValueError('Source modifiée pendant la lecture.') from None
            unavailable+=1
            limited=True
    if _noencrypt(reg): raise ValueError('Encodage modifié ; résultat rejeté.')
    return _finish('UserAssist',rows,examined,ignored,limited,unavailable)


def _read_destlist(path):
    """Read only the named stream using native structured storage. No shell
    resolution, activation, stream writes, LNK execution or object loading."""
    import pythoncom
    pythoncom.CoInitialize()
    storage=stream=None
    try:
        storage=pythoncom.StgOpenStorage(str(path),None,0x20,None,0) # READ | SHARE_DENY_WRITE
        stream=storage.OpenStream('DestList',None,0x10,0) # READ | SHARE_EXCLUSIVE
        data=stream.Read(parser.MAX_DESTLIST+1)
        if not isinstance(data,bytes) or len(data)>parser.MAX_DESTLIST:
            raise ValueError('Flux DestList hors limite.')
        return data
    finally:
        stream=storage=None
        pythoncom.CoUninitialize()


def _offline_jump_copy(path):
    """Reject live Recent/AutomaticDestinations and linked aliases.

    No enumeration or resolution of recorded targets. A copy elsewhere is
    still the user's responsibility; this is a best-effort guard, not a
    filesystem snapshot or a proof of ownership.
    """
    # Check the canonical Windows location and the usual folder layout even
    # if APPDATA is redirected. Do not query or open the live source itself.
    parent = ntpath.normcase(ntpath.normpath(str(path.parent)))
    active = ntpath.normcase(ntpath.normpath(str(details.sources.JUMPLIST_DIR)))
    if parent == active or parent.endswith(r'\microsoft\windows\recent\automaticdestinations'):
        raise ValueError('Choisissez une copie hors du dossier Windows actif.')
    if path.lstat().st_nlink != 1:
        raise ValueError('Copie liée : lecture refusée.')


def jump_list(path,rules,*,reader=None):
    """Selected personal offline copy only. No inferred application mapping.
    Local-file guards and signature comparison are best effort, not a TOCTOU proof.
    """
    _allowed(rules)
    if reader is None and os.name!='nt': raise ValueError('Windows requis.')
    with quiet_disk_errors():
        explorer_preview._check_drive_type(path)
        path=details.checked_local(path)
        if not re.fullmatch(r'[0-9a-f]{16}\.automaticDestinations-ms',path.name,re.I):
            raise ValueError('Nom de copie AutomaticDestinations incompatible.')
        _offline_jump_copy(path)
        before=details._signature(path)
        if not 0<before[0]<=MAX_CONTAINER: raise ValueError('Conteneur hors limite.')
        data=(reader or _read_destlist)(path)
        rows=parser.destlist_preview(data)
        if details.checked_local(path)!=path or before!=details._signature(path):
            raise ValueError('Copie modifiée ; résultat rejeté.')
        _offline_jump_copy(path)
    filtered=[r for r in rows if _displayable(r.reference) and probe_path(r.reference) is not None]
    return _finish('Jump List / DestList',filtered,len(rows),len(rows)-len(filtered),False)


def preview_text(result):
    lines=[f'{result.source} — {result.examined} entrées examinées, {result.ignored} ignorées, {len(result.rows)} affichées.',
           'Aperçu volontaire uniquement ; aucune donnée ajoutée à ORBIT. Dates UTC déclarées par la source, pas preuves d’exécution ou d’ouverture.',
           'Aucune résolution des cibles ; aucun temps d’utilisation déduit.']
    if result.limited: lines.append('Aperçu partiel (limite ou source indisponible).')
    if result.unavailable: lines.append(f'{result.unavailable} familles absentes ou incompatibles.')
    for row in result.rows:
        stamp=row.metadata_time.isoformat() if row.metadata_time else 'Date inconnue'
        counter=f' · compteur brut {row.raw_counter}' if row.raw_counter is not None else ''
        lines.append(f'{stamp} · {row.reference}{counter}')
    return '\n'.join(lines)
