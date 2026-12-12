"""Phase 4: a native qualification must be tied to the exact release."""
import unittest
from scripts import qualify_rc as q


class RCQualificationTests(unittest.TestCase):
    def setUp(self):
        self.version='3.0.0-rc1'; self.source='a'*64; self.suite='b'*64; self.exe='c'*64; self.count=123
        common=dict(finished=True,orbit_version=self.version,odk_version=q.ODK_VERSION,environment={'systeme':'Windows'},source_sha256=self.source,test_suite_sha256=self.suite,source_unchanged_during_run=True,temp_cleanup_incomplete=False,exe_matches_last_setup=True,report_bundle_ready=True,exe_sha256=self.exe)
        def step(name,metrics=None,status='OK',exit_code=0,evidence=None):
            return dict(id=name,metrics=metrics or {},status=status,exit_code=exit_code,evidence=evidence or {})
        self.full=dict(common,mode='complet',run_id='full',status='PARTIEL',history_copy_requested=True,test_progress={'discovered':123,'passed':119,'skipped':4,'failed':0,'expected_failures':0},steps=[
            step('tests',{'tests':123,'skipped':4,'coverage_lines_pct':74},'NON_EXECUTE',evidence={'skipped_tests':[{'class':s,'test':s.rsplit('.',1)[-1]} for s in sorted(q.SKIPS) if not s.startswith('tests.test_explorer_beta.')]}),
            step('toolkit'),step('qt'),step('exe'),step('native',dict.fromkeys(q.NATIVE,1)),
            step('benchmark',dict(rows=100000,insertion_s=.5,recent_s=.1,deep_s=.1,search_s=.5,export_s=1)),
            step('soak',dict(seconds=86400,expected=85392,duration=85392,max_pending=14)),
            step('endurance',dict(wall_seconds=15,samples=15)),step('copy',dict(schema=1,traces=30,intervals=12)),
            step('gpu',status='NON_EXECUTE',exit_code=1)])
        self.setup=dict(common,mode='setup',run_id='setup',status='OK',steps=[step('build',dict(tests=123,skipped=4,exe_bytes=12345))])
        self.build=dict(exe_sha256=self.exe,empreinte_correspond_au_rapport=True,autotest_sources_ok=True,autotest_exe_ok=True,publication_signalee=True,preuve={'last_stage':'Autotest EXE'},tests={'tests':123,'skipped':4})

    def check(self,**kwargs):
        return q.check(self.full,self.setup,self.build,version=self.version,source=self.source,suite=self.suite,count=self.count,**kwargs)

    def step(self,name): return next(s for s in self.full['steps'] if s['id']==name)

    def test_known_skips_and_optional_gpu_do_not_block_automated_gate(self):
        report=self.check(actual_exe=self.exe)
        self.assertTrue(report['automated_windows_ok'],report)
        self.assertFalse(report['stable']); self.assertFalse(report['gpu_required']); self.assertTrue(report['manual_remaining'])
        self.step('gpu')['status']='ECHEC'; self.full['status']='ECHEC'
        self.assertTrue(self.check()['automated_windows_ok'])

    def test_old_build_or_mismatched_hash_is_refused(self):
        self.setup['orbit_version']='3.0.0-beta9'
        self.assertFalse(self.check()['automated_windows_ok'])
        self.setup['orbit_version']=self.version; self.setup['test_suite_sha256']='d'*64
        self.assertFalse(self.check()['automated_windows_ok'])

    def test_wrong_local_exe_is_refused(self):
        self.assertFalse(self.check(actual_exe='d'*64)['automated_windows_ok'])

    def test_unknown_or_unreported_skip_refused(self):
        self.step('tests')['evidence']['skipped_tests'][0]={'class':'tests.test_other.Test.test_unknown','test':'test_unknown'}
        self.assertFalse(self.check()['automated_windows_ok'])

    def test_missing_native_probe_or_failed_qt_refused(self):
        self.step('native')['metrics']['junction_probe']=0
        self.assertFalse(self.check()['automated_windows_ok'])
        self.step('native')['metrics']['junction_probe']=1; self.step('qt')['status']='ECHEC'
        self.assertFalse(self.check()['automated_windows_ok'])

    def test_broken_duration_or_cleanup_refused(self):
        self.step('soak')['metrics']['duration']=85391
        self.assertFalse(self.check()['automated_windows_ok'])
        self.step('soak')['metrics']['duration']=85392; self.full['temp_cleanup_incomplete']=True
        self.assertFalse(self.check()['automated_windows_ok'])

    def test_copy_optional_only_without_consent(self):
        self.full['steps'].remove(self.step('copy'))
        self.assertFalse(self.check()['automated_windows_ok'])
        self.full['history_copy_requested']=False
        self.assertTrue(self.check()['automated_windows_ok'])

    def test_count_coverage_and_duplicate_step_refused(self):
        self.full['test_progress']['passed']=120
        self.assertFalse(self.check()['automated_windows_ok'])
        self.full['test_progress']['passed']=119; self.step('tests')['metrics']['coverage_lines_pct']=69
        self.assertFalse(self.check()['automated_windows_ok'])
        self.step('tests')['metrics']['coverage_lines_pct']=74; self.full['steps'].append(self.step('qt'))
        self.assertFalse(self.check()['automated_windows_ok'])

    def test_malformed_report_never_qualifies(self):
        self.full['steps']=None
        self.assertFalse(self.check()['automated_windows_ok'])
