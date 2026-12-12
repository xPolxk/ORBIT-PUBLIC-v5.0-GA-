"""Experimental P5 parsers for in-memory, explicitly supplied test fixtures.

No registry, file, network, OS or SQLite acquisition. Not called by ORBIT's
runtime collectors. Metadata is never promoted to an activity event. Source
format references and qualification gaps: docs/SOURCES_HISTORIQUES_P5.md.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import codecs
import re
import struct
import xml.etree.ElementTree as ET

MAX_NAME = 32767
MAX_XML = 65536
MAX_DESTLIST = 4 * 1024 * 1024
MAX_ENTRIES = 5000
USERASSIST_GUIDS = {'{CEBFF5CD-ACE2-4F4F-9178-9926F41749EA}', '{F4E57C4B-2036-45F0-A9AB-443BCFE33D9F}'}


@dataclass(frozen=True)
class Preview:
    source: str
    reference: str
    metadata_time: datetime | None
    meaning: str
    raw_counter: int | None = None
    format_version: int | None = None


def valid_reference(value):
    return isinstance(value, str) and 0 < len(value) <= MAX_NAME and not any(ord(ch) < 32 or 0xd800 <= ord(ch) <= 0xdfff for ch in value)


def filetime_metadata(raw):
    # Zero, pre-modern or overflowing dates remain unknown; no current-time fallback.
    if type(raw) is not int or raw <= 0: return None
    try: value = datetime(1601,1,1,tzinfo=timezone.utc) + timedelta(microseconds=raw//10)
    except (OverflowError, ValueError): return None
    return value if value.year >= 1980 and value.year <= 2100 else None


def userassist_preview(guid, version, encoded_name, payload):
    if (guid not in USERASSIST_GUIDS or version != 5 or not valid_reference(encoded_name)
            or not isinstance(payload, bytes) or len(payload) != 72):
        raise ValueError('Format UserAssist expérimental non reconnu.')
    name=codecs.decode(encoded_name,'rot_13')
    # Internal counters/control values are not app references.
    if name.upper().startswith('UEME_') or not valid_reference(name):
        raise ValueError('Référence UserAssist non qualifiée.')
    count=struct.unpack_from('<I',payload,4)[0]
    stamp=struct.unpack_from('<Q',payload,60)[0]
    return Preview('UserAssist',name,filetime_metadata(stamp),'Horodatage déclaré par UserAssist, pas preuve de lancement.',count,version)


_OFFICE=re.compile(r'\[F[0-9A-Fa-f]{8}\]\[T([0-9A-Fa-f]{16})\]\[O[0-9A-Fa-f]{8}\]\*(.+)\Z')


def office_mru_preview(value):
    if not isinstance(value,str) or len(value)>MAX_NAME+64:
        raise ValueError('Valeur Office MRU hors limite.')
    match=_OFFICE.fullmatch(value)
    if not match or not valid_reference(match[2]):
        raise ValueError('Structure Office MRU non qualifiée.')
    return Preview('Office MRU',match[2],filetime_metadata(int(match[1],16)),
                   'Date de métadonnée MRU déclarée, pas preuve certaine d’ouverture.')


_NS='{http://schemas.microsoft.com/win/2004/08/events/event}'


def event_xml_preview(payload):
    # Strict bounded UTF-8 subset only; no DTD, entities, files, EVTX or event body export.
    if not isinstance(payload,bytes) or not 0<len(payload)<=MAX_XML:
        raise ValueError('XML hors limite.')
    text=payload.decode('utf-8-sig')
    if '<!' in text or '\x00' in text: raise ValueError('XML non qualifié.')
    try: event=ET.fromstring(text)
    except ET.ParseError as exc: raise ValueError('XML invalide.') from exc
    def one(parent,name):
        found=parent.findall(_NS+name)
        if len(found)!=1: raise ValueError('Champ XML ambigu ou absent.')
        return found[0]
    if event.tag != _NS+'Event': raise ValueError('Racine XML inattendue.')
    system=one(event,'System')
    provider=one(system,'Provider').get('Name','')
    number=one(system,'EventID').text or ''
    stamp=one(system,'TimeCreated').get('SystemTime','')
    if not re.fullmatch(r'[A-Za-z0-9_. -]{1,128}',provider) or not re.fullmatch(r'[0-9]{1,5}',number) or int(number)>65535:
        raise ValueError('Identité événement non qualifiée.')
    try:
        date=datetime.fromisoformat(stamp.replace('Z','+00:00'))
        if date.tzinfo is None or not 1980<=date.year<=2100: date=None
        else: date=date.astimezone(timezone.utc)
    except (ValueError, OverflowError): date=None
    # Provider + event ID identify a record, not its causal meaning. Ignore EventData/UserData.
    return Preview('Événement XML',f'{provider} / {int(number)}',date,'Date de journalisation, pas date certaine de l’action.')


def destlist_preview(payload):
    """Strict subset of a *raw DestList stream*, not an OLE container reader."""
    if not isinstance(payload,bytes) or len(payload)>MAX_DESTLIST: raise ValueError('DestList hors limite.')
    if not payload: return ()
    if len(payload)<32: raise ValueError('En-tête DestList incomplet.')
    version,count,pinned=struct.unpack_from('<III',payload)
    if version not in (1,3,4) or count>MAX_ENTRIES or pinned>count:
        raise ValueError('Version ou compte DestList non qualifié.')
    offset=32; rows=[]; seen=set(); pins=0
    fixed=114 if version==1 else 130
    trailing=0 if version==1 else 4
    for _ in range(count):
        if offset+fixed>len(payload): raise ValueError('Entrée DestList tronquée.')
        entry=struct.unpack_from('<I',payload,offset+88)[0]
        if entry in seen: raise ValueError('Entrée DestList ambiguë.')
        seen.add(entry)
        stamp=struct.unpack_from('<Q',payload,offset+100)[0]
        pin=struct.unpack_from('<I',payload,offset+108)[0]
        pins+=int(pin!=0xffffffff)
        length=struct.unpack_from('<H',payload,offset+fixed-2)[0]
        start=offset+fixed; end=start+length*2
        if end+trailing>len(payload) or not 0<length<=MAX_NAME:
            raise ValueError('Chemin DestList tronqué ou hors limite.')
        name=payload[start:end].decode('utf-16-le')
        if not valid_reference(name): raise ValueError('Chemin DestList non qualifié.')
        rows.append(Preview('DestList',name,filetime_metadata(stamp),'Modification déclarée de l’entrée DestList, pas preuve d’ouverture.',format_version=version))
        offset=end+trailing
    if offset!=len(payload) or pins!=pinned: raise ValueError('Structure DestList non qualifiée.')
    return tuple(rows)
