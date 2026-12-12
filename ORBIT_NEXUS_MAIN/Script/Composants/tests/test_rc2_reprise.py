"""New qualification tools: real SQLite, bounded portable inventory and ODK scope."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import zipfile
from orbit.collectors import details
from orbit.core.db import connection
from scripts import qualify_chrome_browser as chrome, verify_portable_start as portable
from scripts.odk_core.plan import plan
from scripts.odk_core.config import MODES


class ChromeProof(unittest.TestCase):
    def fixture(self,root, urls):
        source=root/'History'; stamp=details.EPOCH_US+1700000000*1000000
        with connection(source) as c:
            c.execute('CREATE TABLE urls(id INTEGER PRIMARY KEY,url TEXT)')
            c.execute('CREATE TABLE visits(id INTEGER PRIMARY KEY,url INTEGER,visit_time INTEGER,transition INTEGER)')
            c.executemany('INSERT INTO urls VALUES(?,?)',enumerate(urls,1))
            c.executemany('INSERT INTO visits VALUES(?,?,?,0)',((i,i,stamp+i*1000000) for i in range(1,len(urls)+1)))
        return source
    def test_exact_import_exclusions_and_deduplication(self):
        with TemporaryDirectory() as t:
            root=Path(t); result=chrome.verify_history(self.fixture(root,chrome.URLS),root/'orbit.db')
            self.assertEqual((result['visits_fixture'],result['inserted'],result['repeat_inserted'],result['excluded_visits']),(3,2,0,1))
            self.assertTrue(result['exact_timestamps'] and result['domain_only'] and result['path_mode'] and result['full_mode'] and result['source_unchanged'] and result['sqlite_integrity'])
    def test_closed_browser_with_zero_rollback_journal(self):
        with TemporaryDirectory() as t:
            root=Path(t); source=self.fixture(root,chrome.URLS)
            journal=Path(str(source)+'-journal'); journal.write_bytes(b'\x00'*28)
            result=chrome.verify_history(source,root/'orbit.db')
            self.assertEqual(result['inserted'],2); self.assertEqual(journal.read_bytes(),b'\x00'*28)
    def test_wal_snapshot_is_read_only(self):
        with TemporaryDirectory() as t:
            root=Path(t); source=self.fixture(root,chrome.URLS)
            with connection(source) as con:
                self.assertEqual(con.execute('PRAGMA journal_mode=WAL').fetchone()[0],'wal')
                con.execute('UPDATE visits SET visit_time=visit_time+1000000 WHERE id=1'); con.commit()
                wal=Path(str(source)+'-wal'); before=wal.read_bytes()
                result=chrome.verify_history(source,root/'orbit.db')
                self.assertEqual(result['inserted'],2); self.assertEqual(wal.read_bytes(),before)
    def test_refuses_missing_navigation(self):
        with TemporaryDirectory() as t:
            root=Path(t)
            with self.assertRaises(ValueError): chrome.verify_history(self.fixture(root,chrome.URLS[:2]),root/'orbit.db')
            self.assertFalse((root/'orbit.db').exists())
    def test_refuses_nonfixture_visits_before_import(self):
        with TemporaryDirectory() as t:
            root=Path(t)
            with self.assertRaises(ValueError): chrome.verify_history(self.fixture(root,(*chrome.URLS,'https://other.invalid/private')),root/'orbit.db')
            self.assertFalse((root/'orbit.db').exists())


class PortableProof(unittest.TestCase):
    def inventory(self,names):
        from io import BytesIO
        stream=BytesIO()
        with zipfile.ZipFile(stream,'w') as z:
            for name in names: z.writestr(name.replace('\\','~'),b'x')
        # ZipInfo normalizes backslashes on Windows; exercise actual raw ZIP names.
        from io import BytesIO
        with zipfile.ZipFile(BytesIO(stream.getvalue().replace(b'a~b',b'a\\b'))) as z: return portable.archive_members(z)
    def test_valid_relative_members(self):
        self.assertEqual(len(self.inventory(['ORBIT_RUNTIME/ORBIT-RD.exe','ORBIT_RUNTIME/_internal/qt.dll'])),2)
    def test_rejects_unsafe_paths_and_aliases(self):
        for names in (['../secret'],['/secret'],['C:/secret'],['a\\b'],['NUL.txt'],['a/../b'],['a','A'],['a','a/b'],['a/b','a']):
            with self.subTest(names=names), self.assertRaises(ValueError): self.inventory(names)
    def test_child_environment_isolated(self):
        with TemporaryDirectory() as t:
            root=Path(t); env=portable.reduced_environment({'Path':'external-python','PYTHONHOME':'bad','PYTHONPATH':'bad','VIRTUAL_ENV':'bad','ORBIT_INSTALL_PROBE':'bad','QT_PLUGIN_PATH':'bad','APPDATA':'private','SystemRoot':'C:/Windows'},root,Path('C:/Windows'))
            self.assertNotIn('Path',env); self.assertNotIn('external-python',env['PATH']); self.assertFalse(any(k.startswith(('PYTHON','QT_','ORBIT_','VIRTUAL_ENV')) for k in env)); self.assertEqual(Path(env['APPDATA']),root/'APPDATA')
    def test_all_standard_odk_plans_leave_gpu_deferred(self):
        for mode in MODES: self.assertNotIn('gpu',plan(mode,validate_history=mode=='validation'))
    def test_full_archive_exact_inventory_and_tamper(self):
        from tests.test_bis9_consolidation import RuntimeEvidence
        from scripts import setup_modular as modular
        f=RuntimeEvidence(); f.setUp()
        try:
            f.kit()
            from tests.test_setup_auto import deployment
            deployment(f.root)
            archive=modular.export_runtime(f.root,include_odk=True)
            with TemporaryDirectory() as t:
                result=portable.inspect_candidate(f.root,archive,Path(t)); self.assertGreater(result['files'],0)
            with zipfile.ZipFile(archive,'a') as z: z.writestr('private.db','private')
            with TemporaryDirectory() as t:
                with self.assertRaises(ValueError): portable.inspect_candidate(f.root,archive,Path(t))
        finally: f.doCleanups()


class ChromeIndependentOracle(unittest.TestCase):
    def test_real_browser_requires_expected_title(self):
        with TemporaryDirectory() as t:
            root=Path(t); source=ChromeProof().fixture(root,chrome.URLS)
            with self.assertRaisesRegex(ValueError,'titles'):
                chrome.verify_history(source,root/'orbit.db',require_browser_titles=True)
            with connection(source) as con:
                con.execute('ALTER TABLE urls ADD COLUMN title TEXT')
                con.execute("UPDATE urls SET title='ORBIT fixture'")
            result=chrome.verify_history(source,root/'orbit.db',require_browser_titles=True)
            self.assertTrue(result['titles_checked'])

    def test_oracle_rejects_faulty_full_url_transformation(self):
        from unittest.mock import patch
        with TemporaryDirectory() as t:
            root=Path(t); source=ChromeProof().fixture(root,chrome.URLS)
            original=details._detailed_url
            def faulty(raw,legacy,origin,precision):
                return legacy if precision=='full' else original(raw,legacy,origin,precision)
            with patch.object(details,'_detailed_url',side_effect=faulty), self.assertRaisesRegex(ValueError,'Detailed consent'):
                chrome.verify_history(source,root/'orbit.db')
