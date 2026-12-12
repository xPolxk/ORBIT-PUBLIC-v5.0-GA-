"""BIS.9: exact-search memo, runtime compatibility, release evidence and portable kit."""
import contextlib
import io
import json
import shutil
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from orbit.core import history, usage, storage
from orbit.core.db import connection
from scripts import setup_auto as auto, setup_modular as modular
from scripts.odk_core import report, config
from scripts.rd_modulaire import payload
from tests.test_setup_auto import fixture, deployment
from tests.test_odk_hardening import FakeProc, FakeError
from scripts.odk_core.resources import TreeMonitor
ROOT=Path(__file__).resolve().parents[1]

class SearchMemo(unittest.TestCase):
    def test_exact_unicode_and_needles_change(self):
        with sqlite3.connect(':memory:') as con:
            history.setup_search(con)
            for v in ('Straße','Σςσ','İstanbul','a\x00b','a'*2000,'','💜','A B',None):
                for n in ('strasse','σσσ','i\u0307','\x00','a','b','missing','💜','a b',''):
                    got=con.execute('select contains_fold(?,?)',(v,n)).fetchone()[0]
                    self.assertEqual(got,int(n in str(v or '').casefold()))
    def test_high_cardinality_and_repeated_values(self):
        with sqlite3.connect(':memory:') as con:
            history.setup_search(con)
            con.execute('create table x(t text)')
            con.executemany('insert into x values(?)',((str(i)+'é',) for i in range(40000)))
            for needle in ('123','é','absent'):
                self.assertEqual(con.execute('select count(*) from x where contains_fold(t,?)',(needle,)).fetchone()[0],sum(needle in (str(i)+'é').casefold() for i in range(40000)))
    def test_new_session_never_bridges(self):
        seen=[]; u=usage.Usage(sink=lambda *x:seen.append(x)); a=SimpleNamespace(executable='app.exe',pid=1,created=1)
        u.sample(a,1,100); u.new_session(); u.sample(a,2,101); u.sample(a,3,102)
        self.assertEqual([(x[2],x[3]) for x in seen],[(101,102)])

class RuntimeEvidence(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.root=Path(tmp.name)/'ORBIT_v5.fake'; fixture(self.root)
        for name in ('bootstrap.py','payload.py','runtime.spec','runtime_legacy.spec','runtime_bis8.spec'):
            shutil.copyfile(ROOT/'scripts/rd_modulaire'/name,self.root/'scripts/rd_modulaire'/name)
        shutil.copyfile(ROOT/'orbit/assets/orbit.ico',self.root/'orbit/assets/orbit.ico')
    def test_bis8_native_recipe_accepted_without_rebuild(self):
        spec=self.root/'scripts/rd_modulaire/runtime.spec'; new=spec.read_bytes(); spec.write_bytes(spec.with_name('runtime_bis8.spec').read_bytes())
        first=deployment(self.root,install_only=True); spec.write_bytes(new)
        (self.root/'app.py').write_text('import math\nvalue=2\n')
        self.assertEqual(auto.choose(self.root,install_only=True),'modular_update')
        next_=deployment(self.root,install_only=True)
        self.assertTrue(next_['runtime_reused']); self.assertEqual(first['runtime_sha256'],next_['runtime_sha256'])
    def test_bis8_recipe_tamper_refused(self):
        spec=self.root/'scripts/rd_modulaire/runtime.spec'; new=spec.read_bytes(); old=spec.with_name('runtime_bis8.spec');spec.write_bytes(old.read_bytes());deployment(self.root,install_only=True); spec.write_bytes(new);old.write_text('tampered')
        with self.assertRaises(ValueError): auto.choose(self.root,install_only=True)
    def test_warm_report_exact_and_no_new_probe(self):
        first=deployment(self.root,install_only=True)
        runner=Mock(side_effect=AssertionError('unexpected build'))
        with contextlib.redirect_stdout(io.StringIO()): self.assertEqual(auto.run(self.root,runner=runner,install_only=True),0)
        data=json.loads((self.root/auto.REPORT).read_text()); v=data['verified_installation']
        self.assertEqual(v['payload_id'],first['payload_id']); self.assertEqual(v['runtime_sha256'],first['runtime_sha256']); self.assertEqual(v['tests_executed'],0);self.assertIs(v['native_probe_executed'],False);runner.assert_not_called()
    def kit(self):
        (self.root/'tests').mkdir(); (self.root/'tests/test_fixture.py').write_text('pass')
        (self.root/'docs').mkdir();
        for name in ('SETUP_EXE.bat','ODK.bat','LANCER.bat','requirements-odk.txt','README.md','docs/QUALIFICATION_MANIFEST.json','docs/RECETTE_GA_WINDOWS_BIS9.md'):
            (self.root/name).write_text('fixture')
        (self.root/'activity.db').write_bytes(b'PRIVATE');(self.root/'scripts/local.log').write_text('PRIVATE');(self.root/'docs/private.txt').write_text('PRIVATE')
    def test_full_portable_export_is_exact_and_excludes_private_data(self):
        self.kit(); deployment(self.root)
        target=modular.export_runtime(self.root,include_odk=True)
        with zipfile.ZipFile(target) as z:
            self.assertIsNone(z.testzip()); names=set(z.namelist()); self.assertTrue({'ODK.bat','SETUP_EXE.bat','LANCER.bat','scripts/rd_modulaire/runtime_bis8.spec','tests/test_fixture.py','ORBIT_RUNTIME/ORBIT-RD.exe'}<=names)
            self.assertTrue({'activity.db','scripts/local.log','docs/private.txt'}.isdisjoint(names))
            with tempfile.TemporaryDirectory() as t:
                copy=Path(t);z.extractall(copy); self.assertEqual(modular.identity(copy),modular.identity(self.root));self.assertEqual(payload.resolve(copy/modular.RUNTIME).name,payload.resolve(self.root/modular.RUNTIME).name)
    def test_full_portable_refuses_install_only(self):
        self.kit();deployment(self.root,install_only=True)
        with self.assertRaises(ValueError): modular.export_runtime(self.root,include_odk=True)
    def test_full_portable_refuses_linked_source(self):
        self.kit(); target=self.root/'private.py'; target.write_text('pass')
        link=self.root/'scripts/linked.py'
        try: link.symlink_to(target)
        except OSError:
            # Hard links require no developer-mode symlink permission on NTFS.
            import os
            os.link(target,link)
        with self.assertRaises(ValueError): modular.portable_kit_files(self.root)

class ResourceEvidence(unittest.TestCase):
    def test_churn_is_not_zero_cpu_and_recovery(self):
        p=FakeProc(); now=[0.]; monitor=TreeMonitor(1,backend=SimpleNamespace(Process=lambda _:p,cpu_count=lambda:4,Error=FakeError),clock=lambda:now[0])
        monitor.sample(); p.kids=[FakeProc(2,cpu=500.)];now[0]=1;monitor.sample(); self.assertNotIn('tree_cpu_mean_pct',monitor.metrics());p.kids=[];now[0]=2;monitor.sample();p.cpu=1;now[0]=3;monitor.sample();m=monitor.metrics();self.assertEqual(m['tree_cpu_gaps'],2);self.assertEqual(m['tree_cpu_intervals'],1);self.assertEqual(m['tree_cpu_mean_pct'],25)
    def test_old_cpu_protocol_and_gaps_not_compared(self):
        from tests.test_odk_hardening import BaselineTests
        f=BaselineTests();old=f.reference();new=f.reference(3);new['steps'][1]['metrics'].update(tree_cpu_intervals=3,tree_cpu_gaps=0)
        self.assertEqual([x['metric'] for x in report.compare_reports(old,new)],['search_s'])
        old['steps'][1]['metrics'].update(tree_cpu_intervals=3,tree_cpu_gaps=1)
        self.assertEqual([x['metric'] for x in report.compare_reports(old,new)],['search_s'])

class RoadmapEvidence(unittest.TestCase):
    def test_partial_log_never_closes_unobserved_points(self):
        from scripts.qualify_roadmap import audit
        result=audit('test_demo (tests.test_archive_usage.Fixture.test_demo) ... ok\nRan 1 test in 0.1s\nOK\n')
        self.assertEqual(result['points_reviewed'],33);self.assertEqual(result['points_with_lab_evidence'],0)
        self.assertFalse(any(x['ga_certified'] for x in result['points']))
    def test_failed_or_missing_summary_refused(self):
        from scripts.qualify_roadmap import audit
        for raw in ('','Ran 2 tests in 0.1s\nFAILED (errors=1)\n','Ran 2 tests in 0.1s\nOK\nODK_PARALLEL_INCOMPLETE'):
            with self.assertRaises(ValueError):audit(raw)
