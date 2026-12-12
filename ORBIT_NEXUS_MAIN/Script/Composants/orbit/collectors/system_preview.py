"""Voluntary, bounded System/EVTX preview and explicit minimized local System import.

Windows API contract: EvtQuery/EvtNext/EvtRender from pywin32. Provider/ID
labels are indicative, not a qualification of the native payload version.
Only fixed System metadata are returned; no EventData/UserData is retained.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET

from orbit.collectors import details

NS='{http://schemas.microsoft.com/win/2004/08/events/event}'
MAX_XML=65536
MAX_RECORDS=200
MAX_FILE_BYTES=256*1024*1024
# Microsoft Learn, Troubleshoot unexpected reboots using system event logs.
# Full provider names, not an ID alone. The timestamp is the log record time.
LABELS={
    ('Microsoft-Windows-Kernel-General',12):'Signal de démarrage système',
    ('Microsoft-Windows-Kernel-General',13):'Signal d’arrêt système',
    ('Microsoft-Windows-Kernel-Power',41):'Signal de redémarrage non propre',
    ('Microsoft-Windows-Kernel-Power',42):'Signal de transition vers la veille',
    ('Microsoft-Windows-Kernel-Power',107):'Signal de sortie de veille',
    ('Microsoft-Windows-Power-Troubleshooter',1):'Signal de reprise après veille',
    ('EventLog',6008):'Signalement d’un arrêt précédent inattendu',
    ('User32',1074):'Demande d’arrêt ou de redémarrage',
    ('Microsoft-Windows-WindowsUpdateClient',19):'Signal de mise à jour installée',
    ('Microsoft-Windows-WER-SystemErrorReporting',1001):'Signal de redémarrage après erreur système',
    ('Service Control Manager',7045):'Signal d’installation d’un service',
}
# Keep the native XPath within the Windows expression limit. Provider+ID
# pairing is verified independently by the strict parser after rendering.
QUERY="*[System[Channel='System' and ("+' or '.join(f'EventID={i}' if i!=1 else "(EventID=1 and Provider[@Name='Microsoft-Windows-Power-Troubleshooter'])" for _,i in LABELS)+')]]'

@dataclass(frozen=True)
class Record:
    provider: str
    event_id: int
    version: int | None
    logged_utc: str | None
    label: str
    record_id: int | None = None

@dataclass(frozen=True)
class Preview:
    records: tuple[Record,...]
    scanned: int
    rejected: int
    limited: bool


def parse_record(raw):
    if not isinstance(raw,str) or not 0<len(raw)<=MAX_XML or '<!' in raw or '\x00' in raw:
        return None
    try: root=ET.fromstring(raw)
    except (ET.ParseError,ValueError): return None
    def one(parent,name):
        matches=parent.findall(NS+name)
        return matches[0] if len(matches)==1 else None
    if root.tag!=NS+'Event': return None
    system=one(root,'System')
    if system is None: return None
    provider=one(system,'Provider'); event=one(system,'EventID'); channel=one(system,'Channel')
    if provider is None or event is None or channel is None or channel.text!='System': return None
    p=provider.get('Name',''); raw_id=event.text or ''
    if not re.fullmatch(r'[0-9]{1,5}',raw_id): return None
    i=int(raw_id); label=LABELS.get((p,i))
    if label is None: return None
    versions=system.findall(NS+'Version')
    if len(versions)>1: return None
    version=None
    if versions:
        text=versions[0].text or ''
        if not re.fullmatch(r'[0-9]{1,3}',text) or int(text)>255: return None
        version=int(text)
    time_field=one(system,'TimeCreated'); dt=None
    if time_field is not None:
        stamp=time_field.get('SystemTime','')
        # Strict ISO UTC / offset; no naive time or fallback to current time.
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})',stamp):
            try:
                value=datetime.fromisoformat(stamp.replace('Z','+00:00')).astimezone(timezone.utc)
                if 1980<=value.year<=2100: dt=value.isoformat()
            except (ValueError,OverflowError): pass
    ids=system.findall(NS+'EventRecordID')
    rid=None
    if len(ids)==1 and re.fullmatch(r'[0-9]{1,20}',ids[0].text or ''):
        candidate=int(ids[0].text)
        if 0<candidate<2**64: rid=candidate
    return Record(p,i,version,dt,label,rid)


def read_preview(path=None, *, limit=30, cancelled=lambda:False, api=None):
    """Native reader; cap counts, timeouts and parsed payloads. No persistence.

    Call only after explicit user consent, on a read-only worker. EvtQuery or
    EvtRender may still block in a native call; worker quarantine is external.
    """
    if type(limit) is not int or not 1<=limit<=MAX_RECORDS: raise ValueError('Limite d’aperçu invalide.')
    if cancelled(): raise RuntimeError('Aperçu annulé.')
    if api is None:
        if sys.platform!='win32': raise RuntimeError('Aperçu EVTX disponible sous Windows uniquement.')
        import win32evtlog as api
    if path is not None:
        if Path(path).suffix.lower()!='.evtx': raise ValueError('Choisissez un fichier EVTX local.')
        path=details.checked_local(path)
        if path.stat().st_size>MAX_FILE_BYTES: raise ValueError('Fichier EVTX trop volumineux pour cet aperçu.')
        target=str(path); flags=api.EvtQueryFilePath
    else:
        target='System'; flags=api.EvtQueryChannelPath
    flags|=api.EvtQueryReverseDirection
    query=api.EvtQuery(target,flags,QUERY,None)
    records=[]; scanned=0; rejected=0; limited=False
    try:
        # One handle at a time: no abandoned batch on error/cancellation.
        while scanned<limit:
            if cancelled(): raise RuntimeError('Aperçu annulé.')
            handles=api.EvtNext(query,1,1000,0)
            if not handles: break
            if len(handles)!=1:
                for handle in handles: handle.Close()
                raise RuntimeError('Réponse native inattendue.')
            handle=handles[0]
            try:
                raw=api.EvtRender(handle,api.EvtRenderEventXml)
                record=parse_record(raw)
                del raw
            finally: handle.Close()
            scanned+=1
            if record is None: rejected+=1
            else: records.append(record)
        # Conservative at the cap: no extra call or claim of exhaustiveness.
        limited=scanned==limit
    finally: query.Close()
    if cancelled(): raise RuntimeError('Aperçu annulé.')
    return Preview(tuple(records),scanned,rejected,limited)


def preview_text(result):
    lines=['Horodatages de journalisation UTC, non heures certaines des actions. Libellés indicatifs selon fournisseur/ID ; versions de payload non qualifiées. Aucune cause déduite.']
    for r in result.records:
        lines.append(f'{r.logged_utc or "Date inconnue"} · {r.label} · {r.provider} / {r.event_id} · version {r.version if r.version is not None else "inconnue"}')
    return '\n'.join(lines)


def prepare_local_import(rules, *, limit=MAX_RECORDS, now=None, cancelled=lambda:False, api=None):
    """Explicit current System channel only. No raw payload or machine identity.

    If application/folder exclusions exist, fail closed: System metadata alone
    cannot establish that the hidden payload is outside their scope.
    """
    import time
    if rules.apps or rules.folders:
        raise ValueError('Import System indisponible avec des exclusions actives ; aperçu uniquement.')
    now=time.time() if now is None else now
    result=read_preview(limit=limit,cancelled=cancelled,api=api)
    rows=[]; ignored=result.rejected
    for record in result.records:
        if cancelled(): raise RuntimeError('Import annulé.')
        if record.record_id is None or record.logged_utc is None:
            ignored+=1; continue
        stamp=datetime.fromisoformat(record.logged_utc).timestamp()
        if stamp>now+300:
            ignored+=1; continue
        key=details._key(details.SYSTEM,record.provider,record.event_id,record.version,record.record_id,record.logged_utc)
        rows.append((key,'',record.label,stamp,details.SYSTEM,details.sources.REL_MEDIUM,details.CAT_SYSTEM,
                     f'Journal System : {record.provider} / {record.event_id} ; version {record.version if record.version is not None else "inconnue"}. Date de journalisation, libellé indicatif ; aucune cause ni durée déduite.'))
    if cancelled(): raise RuntimeError('Import annulé.')
    return details.ReferenceBatch(tuple(rows),result.scanned,ignored,result.limited)
