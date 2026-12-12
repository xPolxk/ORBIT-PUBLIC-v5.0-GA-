"""RC evidence gates and synthetic-source protection, no real user data."""
import json
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch, Mock
import warnings
import zipfile

from orbit.collectors import historical_sources as h
from orbit.core.privacy import Rules
from scripts import qualify_rc as q
from scripts.odk_probe import volume_fixture_probe
from scripts.odk_core.report import parse_metrics
from tests.test_historical_preview import dest_fixture
from tests import test_rc_qualification as legacy


class RC4QualificationTests(unittest.TestCase):
    def setUp(self):
        self.fixture=legacy.RCQualificationTests(); self.fixture.setUp()
        f=self.fixture; f.version='4.0.0-rc1'
        f.full['orbit_version']=f.setup['orbit_version']=f.version
        f.step('tests')['metrics']['coverage_core_lines_pct']=95.2
        f.step('native')['metrics'].update(dict.fromkeys(q.RC4_NATIVE,1))

    def test_candidate_requires_native_volume_and_jump_list(self):
        f=self.fixture
        self.assertTrue(f.check()['automated_windows_ok'])
        self.assertFalse(f.check()['stable'])
        for metric in q.RC4_NATIVE:
            with self.subTest(metric=metric):
                f.step('native')['metrics'].pop(metric)
                self.assertFalse(f.check()['automated_windows_ok'])
                f.step('native')['metrics'][metric]=True
                self.assertFalse(f.check()['automated_windows_ok'])
                f.step('native')['metrics'][metric]=1

    def test_core_coverage_required(self):
        f=self.fixture
        for value in (94.99,None,True,float('nan')):
            f.step('tests')['metrics']['coverage_core_lines_pct']=value
            self.assertFalse(f.check()['automated_windows_ok'])

    def test_bundle_read_without_extraction(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); archive=root/'A_TRANSMETTRE.zip'; f=self.fixture
            with zipfile.ZipFile(archive,'w') as z:
                for name,data in zip(('ODK_RAPPORT.json','ODK_RAPPORT_SETUP.json','BUILD_RESUME.json'),(f.full,f.setup,f.build)):
                    z.writestr(name,json.dumps(data))
                z.writestr('ODK_RAPPORT_AUTOTEST.json','{}')
            before=archive.read_bytes()
            self.assertEqual(q.load_bundle(archive),(f.full,f.setup,f.build))
            self.assertEqual(list(root.iterdir()),[archive]); self.assertEqual(archive.read_bytes(),before)

    def test_bundle_refuses_unsafe_or_ambiguous_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'bundle.zip'
            link=zipfile.ZipInfo('ODK_RAPPORT_PRECEDENT.json'); link.create_system=3; link.external_attr=(stat.S_IFLNK|0o777)<<16
            for name,data in [('ODK_RAPPORT.json','{}'),('../outside.json','{}'),('ODK_RAPPORT_PRECEDENT.json','x'*(1024*1024+1)),(link,'target')]:
                with self.subTest(name=name),warnings.catch_warnings():
                    warnings.simplefilter('ignore',UserWarning)
                    with zipfile.ZipFile(path,'w',compression=zipfile.ZIP_DEFLATED) as z:
                        for n in ('ODK_RAPPORT.json','ODK_RAPPORT_SETUP.json','BUILD_RESUME.json'): z.writestr(n,'{}')
                        z.writestr(name,data)
                    with self.assertRaises(ValueError): q.load_bundle(path)
            self.assertEqual(list(Path(tmp).iterdir()),[path])

    def test_bundle_rejects_missing_or_non_object(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'bundle.zip'
            with zipfile.ZipFile(path,'w') as z: z.writestr('ODK_RAPPORT.json','{}')
            with self.assertRaises(ValueError): q.load_bundle(path)
            with zipfile.ZipFile(path,'w') as z:
                for n in ('ODK_RAPPORT.json','ODK_RAPPORT_SETUP.json','BUILD_RESUME.json'): z.writestr(n,'[]')
            with self.assertRaises(ValueError): q.load_bundle(path)


class SourceProtectionTests(unittest.TestCase):
    def test_active_jump_list_location_refused_before_stream_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            active=Path(tmp)/'Microsoft'/'Windows'/'Recent'/'AutomaticDestinations'; active.mkdir(parents=True)
            path=active/'0123456789abcdef.automaticDestinations-ms'; path.write_bytes(b'fixture')
            reader=Mock(return_value=dest_fixture())
            with self.assertRaises(ValueError): h.jump_list(path,Rules(),reader=reader)
            reader.assert_not_called(); self.assertEqual(path.read_bytes(),b'fixture')

    def test_configured_active_location_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'0123456789abcdef.automaticDestinations-ms'; path.write_bytes(b'fixture')
            with patch.object(h.details.sources,'JUMPLIST_DIR',path.parent):
                with self.assertRaises(ValueError): h.jump_list(path,Rules(),reader=Mock())

    def test_linked_source_refused(self):
        path=Mock(); path.parent=Path('synthetic'); path.lstat.return_value.st_nlink=2
        with self.assertRaises(ValueError): h._offline_jump_copy(path)

    def test_native_volume_fixture_returns_only_constant_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            target=Path(tmp)/'synthetic.txt'; target.write_bytes(b'ODK')
            fake={'target':'Fichier','size':3,'root':str(target)[:3].upper(),'guid':'synthetic'}
            with patch('orbit.core.volume_probe.inspect_current',return_value=fake):
                self.assertEqual(volume_fixture_probe(target),1)
            with patch('orbit.core.volume_probe.inspect_current',return_value=dict(fake,size=5)):
                with self.assertRaises(RuntimeError): volume_fixture_probe(target)
        self.assertEqual(parse_metrics('native','ODK_METRICS {"jump_list_probe":1,"volume_fixture_probe":1,"guid":"private"}'),{'jump_list_probe':1,'volume_fixture_probe':1})
