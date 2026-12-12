"""Independent ODK evidence retention and comparison diagnostics."""
import json
import tempfile
import threading
import unittest
import uuid
import zipfile
from pathlib import Path
from unittest.mock import patch
from scripts import odk
from scripts.odk_core import bundle, report
from scripts.odk_core.config import KIT_REPORT, BASELINE


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.root=Path(tmp.name)
        (self.root/'orbit').mkdir(); (self.root/'orbit'/'__init__.py').write_text('__version__ = "4.0.0-beta11"')
        (self.root/'app.py').write_text('# synthetic'); (self.root/'requirements.txt').write_text('')

    def execute(self,args,*a,**kw):
        if 'odk_gui_check.py' in str(args[1]): return 'OK',0,'ODK_GUI_OK',.1
        if 'app.py' in str(args[1]):
            Path(args[-1]).write_text('Autotest terminé : code 0',encoding='utf-8'); return 'OK',0,'',.1
        return 'OK',0,'Ran 7 tests in 0.1s\nOK\n',.1

    def run_mode(self,mode,**kw):
        with patch.object(odk,'execute',side_effect=self.execute), patch.dict(odk.os.environ,{'DISPLAY':':fake'}):
            return odk.run(self.root,mode,**kw)

    def share(self):
        return zipfile.ZipFile(self.root/bundle.FOLDER/bundle.SHARE)

    def test_kit_survives_multiple_later_modes_and_only_aggregate(self):
        kit=self.run_mode('kit'); self.assertEqual(kit['status'],'OK')
        self.assertTrue(kit['kit_report_available'])
        for _ in range(3):
            run=self.run_mode('rapide')
            self.assertTrue(run['kit_report_available'])
            with self.share() as z:
                proof=json.loads(z.read(KIT_REPORT))
                self.assertEqual(proof['run_id'],kit['run_id']); self.assertEqual(proof['steps'][0]['metrics']['tests'],7)
                self.assertEqual(proof['status'],'OK'); self.assertNotIn(str(self.root),str(proof))
        self.assertEqual(run['comparison_status'],'MODE_NON_COMPARABLE')

    def test_kit_invalidated_when_sources_change(self):
        self.run_mode('kit'); (self.root/'app.py').write_text('# changed')
        run=self.run_mode('rapide')
        self.assertFalse(run['kit_report_available'])
        with self.share() as z: self.assertNotIn(KIT_REPORT,z.namelist())

    def test_new_cancelled_kit_replaces_old_success(self):
        self.run_mode('kit'); event=threading.Event(); event.set()
        cancelled=self.run_mode('kit',cancel=event)
        self.assertEqual(cancelled['status'],'ANNULE')
        self.run_mode('rapide')
        with self.share() as z:
            proof=json.loads(z.read(KIT_REPORT)); self.assertEqual(proof['status'],'ANNULE'); self.assertEqual(proof['run_id'],cancelled['run_id'])

    def test_new_interrupted_kit_does_not_leave_old_success(self):
        self.run_mode('kit')
        with patch.object(odk,'source_hash',side_effect=OSError('synthetic')):
            with self.assertRaises(OSError): odk.run(self.root,'kit')
        self.assertFalse((self.root/KIT_REPORT).exists())
        self.assertFalse((self.root/bundle.FOLDER/bundle.SHARE).exists())

    def test_summary_drops_free_text_and_rejects_mismatches(self):
        data=self.run_mode('kit'); data['private']='PRIVATE'; data['steps'][0]['reason']='PRIVATE'; data['steps'][0]['metrics']['secret']=10
        projected=bundle.kit_summary(data,data)
        self.assertNotIn('PRIVATE',str(projected)); self.assertNotIn('secret',str(projected))
        self.assertIsNone(bundle.kit_summary(data,dict(data,odk_version='9.0.0')))
        data['steps'][0]['metrics']['skipped']=1
        self.assertIsNone(bundle.kit_summary(data,data))


class ComparisonDiagnostics(unittest.TestCase):
    def fixture(self):
        return {'mode':'complet','finished':True,'status':'OK','source_unchanged_during_run':True,
                'measurement_protocol':2,'environment':{'systeme':'Linux'},'steps':[
                    {'id':'tests','status':'OK','exit_code':0,'metrics':{'tests':7}},
                    {'id':'benchmark','status':'OK','metrics':{'rows':100000,'search_s':.2}}]}

    def test_reasons(self):
        cur=self.fixture()
        for old,new,status in [(None,cur,'REFERENCE_ABSENTE'),(cur,dict(cur,mode='setup'),'MODE_NON_COMPARABLE'),
                (cur,dict(cur,finished=False),'CAMPAGNE_NON_ADMISSIBLE'),(dict(cur,mode='setup'),cur,'REFERENCE_NON_ADMISSIBLE'),
                (dict(cur,environment={}),cur,'ENVIRONNEMENT_DIFFERENT'),(dict(cur,measurement_protocol=1),cur,'PROTOCOLE_DIFFERENT'),
                (dict(cur,steps=cur['steps'][:1]),cur,'AUCUNE_MESURE_COMMUNE')]:
            with self.subTest(status=status): self.assertEqual(report.comparison_context(old,new),([],status))
        rows,status=report.comparison_context(cur,cur); self.assertEqual(status,'COMPATIBLE'); self.assertEqual(rows[0]['delta'],0)

    def test_reference_reader_bounds_and_invalid_types(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/BASELINE
            self.assertIsNone(report.read_comparison_reference(path))
            path.write_text('[]'); self.assertIsNone(report.read_comparison_reference(path))
            path.write_text('x'*(1024*1024+1)); self.assertIsNone(report.read_comparison_reference(path))
            cur=self.fixture(); path.write_text(json.dumps(cur)); self.assertEqual(report.read_comparison_reference(path),cur)
