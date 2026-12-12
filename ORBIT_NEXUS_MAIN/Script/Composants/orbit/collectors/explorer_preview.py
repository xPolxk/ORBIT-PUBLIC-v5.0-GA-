"""Voluntary local previews. No automatic scanning or history writes."""
from collections import Counter
from pathlib import Path
import os
import ntpath
import shutil
import sqlite3
import stat
import time

from orbit.collectors import details, sources
from orbit.core import explorer
from orbit.core.native_io import quiet_disk_errors


def _check_drive_type(path, kernel=None):
    """Reject nonlocal/optical roots before reading metadata; Windows only."""
    if kernel is None and os.name != 'nt':
        return
    import ctypes
    value = os.path.abspath(os.fspath(path)) if kernel is None else os.fspath(path)
    drive, tail = ntpath.splitdrive(value.replace('/', '\\'))
    if len(drive) != 2 or drive[1] != ':' or not tail.startswith('\\'):
        raise ValueError('Volume local requis.')
    k = kernel if kernel is not None else ctypes.windll.kernel32
    if k.GetDriveTypeW(drive + '\\') not in (2, 3, 6):
        raise ValueError('Volume distant, optique ou indisponible.')


def folder_preview(path,rules,*,limit=200):
    with quiet_disk_errors():
        _check_drive_type(path)
        return _folder_preview(path,rules,limit=limit)


def _folder_preview(path,rules,*,limit=200):
    if type(limit) is not int or not 1<=limit<=200: raise ValueError('Limite invalide.')
    root=details.checked_local(path,directory=True)
    if rules.excludes(str(root),root.name): raise ValueError('Dossier exclu.')
    rows=[]; examined=0; ignored=0; limited=False
    with os.scandir(root) as iterator:
        for entry in iterator:
            if examined==limit: limited=True; break
            examined+=1
            try:
                if rules.excludes(entry.path,entry.name): ignored+=1; continue
                info=entry.stat(follow_symlinks=False)
                if stat.S_ISLNK(info.st_mode) or getattr(info,'st_file_attributes',0)&0x00441400:
                    ignored+=1; continue
                if not stat.S_ISREG(info.st_mode) and not stat.S_ISDIR(info.st_mode): ignored+=1; continue
                stamp=explorer.utc_stamp(info.st_mtime)
                birth=explorer.utc_stamp(getattr(info,'st_birthtime',None))
                rows.append((entry.name,'Dossier' if stat.S_ISDIR(info.st_mode) else 'Fichier',
                    None if stat.S_ISDIR(info.st_mode) else info.st_size,
                    stamp.isoformat() if stamp else None,birth.isoformat() if birth else None))
            except OSError: ignored+=1
    return {'rows':tuple(sorted(rows,key=lambda r:r[0].casefold())), 'examined':examined,'ignored':ignored,'limited':limited}


def folder_text(result):
    lines=[f"{result['examined']} entrées examinées, {result['ignored']} ignorées. " + ('Limite atteinte ; liste partielle.' if result['limited'] else ''),
           'Métadonnées du dossier sélectionné, non récursif ; aucune lecture de contenu, aucun historique de changements ou d’ouverture déduit. Dates UTC.']
    for name,kind,size,modified,birth in result['rows']:
        lines.append(f'{name} · {kind} · {size if size is not None else "—"} octets · modifié {modified or "—"} · créé {birth or "—"}')
    return '\n'.join(lines)


def browser_preview(path,browser,rules,*,limit=2000,domains=(),now=None):
    with quiet_disk_errors():
        _check_drive_type(path)
        return _browser_preview(path,browser,rules,limit=limit,domains=domains,now=now)


def prepare_browser_import(path,browser,rules,*,limit=2000,domains=(),now=None):
    """Voluntary offline import; only minimized rows leave the reader."""
    with quiet_disk_errors():
        _check_drive_type(path)
        if rules.folders:
            raise ValueError('Origine de la copie inconnue : exclusions de dossiers actives.')
        return _browser_preview(path,browser,rules,limit=limit,domains=domains,now=now,persist=True)


def _browser_preview(path,browser,rules,*,limit=2000,domains=(),now=None,persist=False):
    """Explicit OFFLINE copy only; never open a live browser SQLite/WAL.
    Aggregate by UTC date, no host/path/title retained. Source names are fixed.
    """
    if browser not in ('Edge','Firefox') or type(limit) is not int or not 1<=limit<=2000:
        raise ValueError('Navigateur ou limite invalide.')
    path=details.checked_local(path)
    name='msedge.exe' if browser=='Edge' else 'firefox.exe'
    expected='History' if browser=='Edge' else 'places.sqlite'
    if path.name!=expected or rules.excludes(str(path),name): raise ValueError('Copie de profil incompatible ou exclue.')
    details._check_sidecars(path)
    initial=details._signature(path)
    if initial[0]>details.MAX_CHROME_BYTES: raise ValueError('Copie trop volumineuse.')
    now=time.time() if now is None else now
    counts=Counter(); rows=[]; examined=0; ignored=0; limited=False
    # immutable mode deliberately restricted to user-selected offline copies.
    con=sqlite3.connect(path.as_uri()+'?mode=ro&immutable=1',uri=True,timeout=1)
    try:
        con.execute('PRAGMA trusted_schema=OFF'); con.execute('PRAGMA query_only=ON')
        deadline=time.monotonic()+3
        con.set_progress_handler(lambda:int(time.monotonic()>deadline),1000)
        tables=('visits','urls') if browser=='Edge' else ('moz_historyvisits','moz_places')
        for table in tables:
            if con.execute('SELECT type FROM sqlite_master WHERE name=?',(table,)).fetchone()!=('table',): raise ValueError('Schéma inconnu.')
        if con.execute('PRAGMA quick_check').fetchall()!=[('ok',)]: raise ValueError('Copie incohérente.')
        query=('SELECT v.id,v.visit_time,u.url FROM visits v JOIN urls u ON u.id=v.url WHERE (v.transition & 255) NOT IN (3,4) ORDER BY v.visit_time DESC,v.id DESC' if browser=='Edge' else
               'SELECT v.id,v.visit_date,p.url FROM moz_historyvisits v JOIN moz_places p ON p.id=v.place_id WHERE v.visit_type NOT IN (4,8) ORDER BY v.visit_date DESC,v.id DESC')
        for visit_id,raw,url in con.execute(query+' LIMIT ?',(limit+1,)):
            if examined==limit: limited=True; break
            examined+=1
            origin=details.safe_url(url)
            if not origin or type(raw) is not int or type(visit_id) is not int or visit_id<=0: ignored+=1; continue
            from urllib.parse import urlsplit
            if details.domain_excluded(urlsplit(origin).hostname,domains): ignored+=1; continue
            stamp=(raw-(details.EPOCH_US if browser=='Edge' else 0))/1_000_000
            dt=explorer.utc_stamp(stamp)
            if dt is None or stamp>now+300: ignored+=1; continue
            counts[dt.date().isoformat()]+=1
            if persist:
                source=details.EDGE if browser=='Edge' else details.FIREFOX
                # Scoped to this copy path; no raw URL/path/title stored.
                key=details._key(source,str(path).casefold() if os.name=='nt' else str(path),visit_id,raw,origin)
                rows.append((key,origin,urlsplit(origin).hostname,stamp,source,sources.REL_MEDIUM,details.CAT_WEB,
                             'Visite déclarée par '+browser+' ; copie hors ligne, hôte seul. Ni présence ni durée certaine.'))
    finally: con.close()
    details._check_sidecars(path)
    if initial!=details._signature(path): raise ValueError('Copie modifiée ; résultat rejeté.')
    if persist: return details.ReferenceBatch(tuple(rows),examined,ignored,limited)
    return {'browser':browser,'days':tuple(sorted(counts.items(),reverse=True)), 'examined':examined,'ignored':ignored,'limited':limited}


def browser_text(result):
    return '\n'.join([f"{result['browser']} : {result['examined']} références examinées, {result['ignored']} ignorées.",
        'Aperçu agrégé UTC sur copie hors ligne ; aucune URL ni visite ajoutée à ORBIT. Visites déclarées, pas du temps d’écran.',
        'Limite atteinte ; aperçu partiel.' if result['limited'] else '']+[f'{d} : {n}' for d,n in result['days']])


def hardware_preview(path=None, *, kernel=None):
    """No device identifiers, network inspection, GPU or background sampler."""
    result={'logical_cpu':os.cpu_count(),'disk_total':None,'disk_free':None,'ram_total':None,'ram_available':None,'battery_percent':None,'ac_connected':None}
    if path is not None:
        with quiet_disk_errors():
            _check_drive_type(path)
            root=details.checked_local(path,directory=True)
            usage=shutil.disk_usage(root); result.update(disk_total=usage.total,disk_free=usage.free)
    if os.name=='nt' or kernel is not None:
        import ctypes
        class Memory(ctypes.Structure):
            _fields_=[('length',ctypes.c_uint32),('load',ctypes.c_uint32)]+[(s,ctypes.c_uint64) for s in ('total','available','page_total','page_available','virtual_total','virtual_available','extended')]
        class Power(ctypes.Structure):
            _fields_=[('ac',ctypes.c_ubyte),('flag',ctypes.c_ubyte),('percent',ctypes.c_ubyte),('reserved',ctypes.c_ubyte),('life',ctypes.c_uint32),('full',ctypes.c_uint32)]
        try:
            k=kernel if kernel is not None else ctypes.windll.kernel32; m=Memory(); m.length=ctypes.sizeof(m)
            if k.GlobalMemoryStatusEx(ctypes.byref(m)) and 0<=m.available<=m.total and m.total:
                result.update(ram_total=m.total,ram_available=m.available)
            p=Power()
            if k.GetSystemPowerStatus(ctypes.byref(p)):
                if p.ac in (0,1): result['ac_connected']=bool(p.ac)
                if p.flag!=255 and not p.flag&128 and p.percent<=100: result['battery_percent']=p.percent
        except (AttributeError,OSError,ValueError): pass
    return result


def hardware_text(result):
    lines=['Instantané local ; aucun historique matériel enregistré. GPU et températures non mesurés.']
    for k,label in [('logical_cpu','Processeurs logiques'),('ram_total','RAM totale'),('ram_available','RAM disponible'),('disk_total','Capacité du volume'),('disk_free','Espace libre'),('battery_percent','Batterie'),('ac_connected','Secteur')]:
        v=result[k]
        if v is None: value='Indisponible'
        elif k in ('ram_total','ram_available','disk_total','disk_free'): value=f'{v/1024**3:.2f} Gio'
        elif k=='ac_connected': value='Oui' if v else 'Non'
        else: value=str(v)+(' %' if k=='battery_percent' else '')
        lines.append(f'{label} : {value}')
    return '\n'.join(lines)
