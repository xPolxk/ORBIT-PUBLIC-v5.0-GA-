"""Synthetic format fixtures; never inspect actual registry or disk history."""
import codecs
import random
import struct
import unittest
from datetime import datetime, timezone
from orbit.collectors import historical_preview as h

STAMP=132223104000000000  # 2020-01-01 UTC
DATE=datetime(2020,1,1,tzinfo=timezone.utc)
GUID='{CEBFF5CD-ACE2-4F4F-9178-9926F41749EA}'


def user_fixture(stamp=STAMP):
    raw=bytearray(72); struct.pack_into('<I',raw,4,12); struct.pack_into('<Q',raw,60,stamp)
    return bytes(raw)


def dest_fixture(version=3, stamp=STAMP):
    path=r'C:\Synthetic\Example.txt'.encode('utf-16-le')
    header=bytearray(32); struct.pack_into('<III',header,0,version,1,0)
    entry=bytearray(114 if version==1 else 130)
    struct.pack_into('<I',entry,88,1); struct.pack_into('<Q',entry,100,stamp)
    struct.pack_into('<I',entry,108,0xffffffff); struct.pack_into('<H',entry,len(entry)-2,len(path)//2)
    return bytes(header+entry+path+(b'\0'*4 if version!=1 else b''))


def xml_fixture(stamp='2020-01-01T00:00:00.0000000Z'):
    return (f'<Event xmlns="http://schemas.microsoft.com/win/2004/08/events/event"><System><Provider Name="Synthetic-Provider"/><EventID>42</EventID><TimeCreated SystemTime="{stamp}"/></System><EventData><Data>PRIVATE</Data></EventData></Event>').encode()


class HistoricalPreviewTests(unittest.TestCase):
    def test_userassist_layout_and_qualified_semantics(self):
        r=h.userassist_preview(GUID,5,codecs.encode(r'C:\Synthetic\App.exe','rot_13'),user_fixture())
        self.assertEqual(r.reference,r'C:\Synthetic\App.exe'); self.assertEqual(r.metadata_time,DATE)
        self.assertEqual(r.raw_counter,12); self.assertIn('pas preuve',r.meaning)
        self.assertFalse(hasattr(r,'event_time'))
    def test_userassist_unknown_formats_and_control(self):
        for args in [(GUID,3,'test',user_fixture()),(GUID,5,'test',b'x'*71),('unknown',5,'test',user_fixture()),(GUID,5,codecs.encode('UEME_CTLSESSION','rot_13'),user_fixture())]:
            with self.assertRaises(ValueError): h.userassist_preview(*args)
    def test_unknown_filetimes(self):
        for raw in (0,-1,1,2**64-1,None,True): self.assertIsNone(h.filetime_metadata(raw))
        self.assertIsNone(h.userassist_preview(GUID,5,'demo',user_fixture(0)).metadata_time)
    def test_office_metadata_not_path_timestamp(self):
        r=h.office_mru_preview(f'[F00000000][T{STAMP:016X}][O00000000]*C:\\Synthetic\\File.docx')
        self.assertEqual(r.metadata_time,DATE); self.assertIn('MRU',r.meaning)
        with self.assertRaises(ValueError): h.office_mru_preview('C:\\file.docx')
    def test_office_bad_timestamp_or_oversize(self):
        for raw in ('[F00000000][Txyz][O00000000]*a','x'*40000,'[F00000000][T0000000000000000][O00000000]*a\x00'):
            with self.assertRaises(ValueError): h.office_mru_preview(raw)
    def test_event_xml_minimized(self):
        r=h.event_xml_preview(xml_fixture()); self.assertEqual(r.metadata_time,DATE)
        self.assertEqual(r.reference,'Synthetic-Provider / 42'); self.assertNotIn('PRIVATE',repr(r))
        self.assertIn('journalisation',r.meaning)
    def test_event_rejects_dtd_duplicate_wrong_namespace(self):
        for raw in (b'<!DOCTYPE Event SYSTEM "file:///private">'+xml_fixture(),xml_fixture().replace(b'<EventID>42</EventID>',b'<EventID>42</EventID><EventID>43</EventID>'),b'<Event><System/></Event>',b'x'*65537):
            with self.assertRaises(ValueError): h.event_xml_preview(raw)
    def test_event_unknown_naive_time(self):
        for value in ('2020-01-01T00:00:00','invalid','9999-12-31T23:59:59Z'):
            self.assertIsNone(h.event_xml_preview(xml_fixture(value)).metadata_time)
    def test_destlist_supported_raw_streams(self):
        for version in (1,3,4):
            r,=h.destlist_preview(dest_fixture(version)); self.assertEqual(r.format_version,version)
            self.assertEqual(r.metadata_time,DATE); self.assertIn('Modification',r.meaning)
        self.assertEqual(h.destlist_preview(b''),())
    def test_destlist_truncation_and_count(self):
        raw=dest_fixture(); bad=bytearray(raw); struct.pack_into('<I',bad,4,5001)
        for sample in (raw[:-1],raw+b'x',bytes(bad),b'\x00'*32,raw[:10]):
            with self.assertRaises(ValueError): h.destlist_preview(sample)
    def test_destlist_fuzz_bounded(self):
        rand=random.Random(741)
        for _ in range(250):
            raw=rand.randbytes(rand.randrange(1,350))
            try: result=h.destlist_preview(raw)
            except ValueError: continue
            self.assertLessEqual(len(result),h.MAX_ENTRIES)
