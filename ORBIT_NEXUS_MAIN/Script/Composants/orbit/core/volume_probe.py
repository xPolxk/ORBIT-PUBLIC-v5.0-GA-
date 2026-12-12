"""Voluntary inspection of a CURRENT local path; never historic identity.

No content read, no enumeration, no persistence. Run only on a bounded reader.
Windows calls may stall despite thread-local error suppression.
"""
import ctypes
from ctypes import wintypes
import ntpath
import os
import re
import stat
from orbit.core.native_io import quiet_disk_errors
from orbit.collectors import sources

_GUID = re.compile(r'\\\\\?\\Volume\{[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\}\\', re.I)
_RESERVED = re.compile(r'(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³]|CONIN\$|CONOUT\$)(?:\.|$)', re.I)


def probe_path(path):
    """Strict ordinary DOS path; no device/UNC/ADS, aliases or traversal."""
    if not isinstance(path, str) or not path or len(path)>32767:
        return None
    path=path.replace('/', '\\')
    drive, tail=ntpath.splitdrive(path)
    if not re.fullmatch(r'[A-Za-z]:', drive) or not tail.startswith('\\'):
        return None
    parts=tail[1:].split('\\')
    if parts==['']: return drive.upper()+'\\'
    for part in parts:
        if (not part or part in ('.','..') or part.endswith((' ','.')) or _RESERVED.match(part.split('.',1)[0].rstrip(' '))
                or re.search(r'~[0-9]+(?:\.|$)',part) or any(ord(c)<32 or c in ':<>"|?*' for c in part)):
            return None
    return drive.upper()+tail


def _kernel():
    k=ctypes.WinDLL('kernel32',use_last_error=True)
    k.GetLogicalDrives.argtypes=[]; k.GetLogicalDrives.restype=wintypes.DWORD
    k.GetDriveTypeW.argtypes=[wintypes.LPCWSTR]; k.GetDriveTypeW.restype=wintypes.UINT
    k.GetVolumeNameForVolumeMountPointW.argtypes=[wintypes.LPCWSTR,wintypes.LPWSTR,wintypes.DWORD]
    k.GetVolumeNameForVolumeMountPointW.restype=wintypes.BOOL
    return k


def _root_info(path,k):
    root=path[:3]
    mask=k.GetLogicalDrives()
    if not mask or not mask & (1 << (ord(root[0])-ord('A'))):
        raise ValueError('Lecteur absent ou indisponible.')
    kind=k.GetDriveTypeW(root)
    if kind not in (2,3,6): raise ValueError('Lecteur non local ou optique.')
    buf=ctypes.create_unicode_buffer(64)
    guid=''
    if k.GetVolumeNameForVolumeMountPointW(root,buf,len(buf)) and _GUID.fullmatch(buf.value):
        guid=buf.value
    return root,kind,guid


def inspect_current(path, rules, name='', *, kernel=None, guard=None, lstat=None):
    path=probe_path(path)
    # Folder aliases cannot be safely reconciled with existing exclusions.
    if path is None or rules.folders or rules.excludes(path,name):
        raise ValueError('Cible non qualifiée ou exclusions actives.')
    if kernel is None and os.name!='nt': raise ValueError('Windows requis.')
    k=kernel if kernel is not None else _kernel()
    guard=guard if guard is not None else sources.local_non_redirected_path
    lstat=lstat if lstat is not None else os.lstat
    with quiet_disk_errors(k):
        root,kind,guid=_root_info(path,k)
        if not guid: raise ValueError('Volume de la racine non identifié ; cible non vérifiée.')
        # Do not open or resolve redirected targets, including cloud placeholders.
        if not guard(path): raise ValueError('Cible absente, redirigée ou inaccessible.')
        info=lstat(path)
        if stat.S_ISLNK(info.st_mode) or getattr(info,'st_file_attributes',0)&0x00441400:
            raise ValueError('Cible redirigée.')
        if stat.S_ISREG(info.st_mode): target='Fichier'; size=info.st_size
        elif stat.S_ISDIR(info.st_mode): target='Dossier'; size=None
        else: raise ValueError('Type de cible non qualifié.')
        if _root_info(path,k)!=(root,kind,guid): raise ValueError('Le volume a changé pendant la lecture.')
    return {'root':root,'drive_type':{2:'Amovible',3:'Fixe',6:'RAM'}[kind], 'guid':guid, 'target':target,'size':size}


def describe(result):
    lines=['Vérification actuelle uniquement — aucune identité historique déduite.',
           f"Lecteur actuel : {result['root']} · {result['drive_type']}",
           f"Volume de la racine : {result['guid'] or 'Non fourni'}", f"Cible actuelle : {result['target']}"]
    if result['size'] is not None: lines.append(f"Taille actuelle : {result['size']} octets")
    lines.append('Ne prouve ni une ouverture passée ni l’identité du disque physique. Résultat non enregistré.')
    return '\n'.join(lines)
