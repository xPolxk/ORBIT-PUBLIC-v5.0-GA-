import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from orbit.collectors import system_preview as s


def xml(provider='Microsoft-Windows-Kernel-General',event=12,version='0',stamp='2026-12-07T10:00:00.1234567Z',channel='System'):
    return f'<Event xmlns="http://schemas.microsoft.com/win/2004/08/events/event"><System><Provider Name="{provider}"/><EventID>{event}</EventID><Version>{version}</Version><TimeCreated SystemTime="{stamp}"/><Channel>{channel}</Channel><Computer>PRIVATE_PC</Computer><Security UserID="PRIVATE_USER"/></System><EventData><Data>PRIVATE_PATH</Data></EventData></Event>'


class Handle:
    def __init__(self,value=None): self.value=value; self.closed=0
    def Close(self): self.closed+=1


class API:
    EvtQueryFilePath=2; EvtQueryChannelPath=1; EvtQueryReverseDirection=512; EvtRenderEventXml=1
    def __init__(self,rows): self.rows=list(rows); self.query=Handle(); self.handles=[]; self.calls=[]
    def EvtQuery(self,*args): self.calls.append(args); return self.query
    def EvtNext(self,query,count,timeout,flags):
        assert count==1 and timeout==1000 and flags==0
        if not self.rows: return ()
        h=Handle(self.rows.pop(0)); self.handles.append(h); return (h,)
    def EvtRender(self,handle,flags):
        if isinstance(handle.value,Exception): raise handle.value
        return handle.value


class SystemPreviewTests(unittest.TestCase):
    def test_strict_provider_channel_pair_and_minimal_data(self):
        r=s.parse_record(xml()); self.assertEqual(r.event_id,12); self.assertEqual(r.version,0)
        self.assertIn('+00:00',r.logged_utc); self.assertNotIn('PRIVATE',str(r))
        self.assertIsNone(s.parse_record(xml(provider='Other')))
        self.assertIsNone(s.parse_record(xml(channel='Security')))
        self.assertIsNone(s.parse_record(xml(event=41)))

    def test_abnormal_restart_timestamp_not_cause(self):
        r=s.parse_record(xml(provider='Microsoft-Windows-Kernel-Power',event=41,version='8'))
        self.assertIn('non propre',r.label); self.assertEqual(r.version,8)
        self.assertIsNone(s.parse_record(xml(version='999')))
        r=s.parse_record(xml(stamp='2026-12-07T10:00:00'))
        self.assertIsNone(r.logged_utc)

    def test_malformed_and_oversize_or_entities_refused(self):
        for raw in ('<!DOCTYPE Event [<!ENTITY x "secret">]>'+xml(),'x'*65537,'<Event>',xml().replace('<Version>0</Version>','<Version>0</Version><Version>1</Version>')):
            self.assertIsNone(s.parse_record(raw))

    def test_bounded_native_preview_and_handle_cleanup(self):
        api=API([xml(),xml(provider='Other'),xml()]); result=s.read_preview(limit=2,api=api)
        self.assertEqual((len(result.records),result.scanned,result.rejected,result.limited),(1,2,1,True))
        self.assertEqual(api.calls[0][:2],('System',513)); self.assertIsNone(api.calls[0][-1]); self.assertIn("Channel='System'",api.calls[0][2]); self.assertEqual(api.calls[0][2].count('EventID='),11); self.assertIn("Provider[@Name='Microsoft-Windows-Power-Troubleshooter']",api.calls[0][2])
        self.assertEqual(api.query.closed,1); self.assertEqual([h.closed for h in api.handles],[1,1])
        self.assertNotIn('PRIVATE',s.preview_text(result))

    def test_api_error_closes_query_and_record(self):
        api=API([OSError('synthetic')])
        with self.assertRaises(OSError): s.read_preview(api=api)
        self.assertEqual(api.query.closed,1); self.assertEqual(api.handles[0].closed,1)

    def test_cancel_before_native_access(self):
        api=API([xml()])
        with self.assertRaises(RuntimeError): s.read_preview(api=api,cancelled=lambda:True)
        self.assertEqual(api.calls,[])

    def test_explicit_evtx_only_and_no_read_on_wrong_extension(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'test.evtx'; p.write_bytes(b'fake'); api=API([xml()])
            with patch.object(s.details,'checked_local',return_value=p) as check:
                result=s.read_preview(p,api=api); self.assertFalse(result.limited); check.assert_called_once_with(p)
            self.assertEqual(api.calls[0][:2],(str(p),514))
            with self.assertRaises(ValueError): s.read_preview(p.with_suffix('.txt'),api=API([]))

    def test_invalid_limit_refused(self):
        for n in (0,201,True,'3'):
            with self.assertRaises(ValueError): s.read_preview(limit=n,api=API([]))
