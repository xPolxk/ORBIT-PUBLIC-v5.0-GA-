"""Run from the root of BIS.3: python /path/ORBIT_SETUP_1000.py --root . --out results.json
1000 fault-injection executions of the classic setup orchestration on Linux.
No native Windows, Qt or PyInstaller execution; all generated executables are fake PE fixtures.
"""
import argparse, contextlib, hashlib, io, json, os, random, statistics, struct, subprocess, sys, tempfile, time, zipfile
from collections import Counter
from pathlib import Path
from unittest.mock import patch

p=argparse.ArgumentParser(); p.add_argument('--root',required=True); p.add_argument('--out',required=True); p.add_argument('--repeats',type=int,default=50); a=p.parse_args()
root_src=Path(a.root).resolve(); sys.path.insert(0,str(root_src))
from scripts import build_windows as b, setup_cache as c, odk
from scripts.odk_core.report import source_hash

PROFILES=['cold','warm_deps','warm_cache','changed_source','bad_cache','changed_dependencies','venv_fail','install_fail','tests_fail','source_exit','source_no_report','source_timeout','pack_fail','missing_exe','bad_pe','exe_exit','exe_no_report','exe_timeout','source_mutation','publish_locked']
SUCCESS=set(PROFILES[:6])
class WinOS:
    name='nt'; pathsep=';'
    def __init__(self,fail=False): self.fail=fail
    def __getattr__(self,k): return getattr(os,k)
    def replace(self,src,dst):
        if self.fail and Path(dst).name=='ORBIT.exe': raise PermissionError('simulated lock')
        return os.replace(src,dst)

def check(test, msg):
    if not test: raise AssertionError(msg)

def scenario(profile,i):
    rng=random.Random(i*43+7919); parallel=i%2==0
    start=time.perf_counter()
    with tempfile.TemporaryDirectory(prefix='orbit-setup-') as tmp:
        root=Path(tmp)/(['normal','espace test','accent-é','unicode-測試','long '+('a'*70)][i%5]); root.mkdir()
        for name in ('scripts','tests','orbit/assets'): (root/name).mkdir(parents=True,exist_ok=True)
        (root/'app.py').write_text('# fixture '+str(i),encoding='utf-8'); (root/'orbit'/'__init__.py').write_text('__version__ = "5.0.0-beta-bis.3"',encoding='utf-8')
        (root/'scripts'/'build_windows.py').write_bytes((root_src/'scripts'/'build_windows.py').read_bytes())
        (root/'requirements.txt').write_bytes((root_src/'requirements.txt').read_bytes()); (root/'requirements-odk.txt').write_bytes((root_src/'requirements-odk.txt').read_bytes())
        (root/'tests'/'test_fixture.py').write_text('# fixture')
        (root/'orbit'/'assets'/'orbit.ico').write_bytes(b'fixture')
        old=b'old executable '+rng.randbytes(12); previous=root/'ORBIT.exe'; previous.write_bytes(old)
        pe=bytearray(132); pe[:2]=b'MZ'; struct.pack_into('<I',pe,60,128); pe[128:]=b'PE\x00\x00'; payload=bytes(pe)+rng.randbytes(1+i%64)
        python=root/'.build-venv'/'Scripts'/'python.exe'
        cold=profile in ('cold','venv_fail','install_fail')
        if not cold: python.parent.mkdir(parents=True); python.write_bytes(b'fake python')
        info={'packages':c.pins(root),'python':'fixture','platform':'win-amd64'}
        before=source_hash(root); seeded=None
        if profile in ('warm_cache','changed_source','bad_cache','changed_dependencies'):
            key=c.cache_key(root,info); seeded,_=c.begin_cache(root,key); c.build_paths(seeded,before); c.finish_cache(root,key,seeded)
            if profile=='changed_source': (root/'app.py').write_text('# changed '+str(i))
            if profile=='bad_cache': (root/'.build'/'cache-ready.json').write_text('{bad json')
            if profile=='changed_dependencies': info=dict(info,python='new fixture')
        installed=not cold; calls=[]
        def inventory(*_): return info if installed else None
        def stage(label,args,log,root,**kw):
            nonlocal installed
            calls.append(label); print('\n=== '+label+' ==='); log.write('\n=== '+label+' ===\n')
            if label=='Création de l’environnement isolé':
                if profile=='venv_fail': raise RuntimeError('simulated venv fail')
                python.parent.mkdir(parents=True,exist_ok=True); python.write_bytes(b'fake python')
            elif label=='Installation des dépendances':
                if profile=='install_fail': raise RuntimeError('simulated install fail')
                installed=True
            elif label=='Tests automatisés':
                if profile=='tests_fail': raise RuntimeError('simulated test fail')
                line='Ran 1 test in 0.1s\n\nOK\n'; print(line); log.write(line)
            elif label=='Compilation PyInstaller':
                if profile=='pack_fail': raise RuntimeError('simulated packaging fail')
                args=list(args); dest=Path(args[args.index('--distpath')+1]); check(not (dest/'ORBIT.exe').exists(),'candidate not fresh')
                if profile!='missing_exe': (dest/'ORBIT.exe').write_bytes(b'bad PE' if profile=='bad_pe' else payload)
        def run_selftest(args,**kw):
            report=Path(args[-1]); source=report.name=='source.selftest.txt'; key='source' if source else 'exe'; calls.append(key+'_probe')
            if profile==key+'_timeout': raise subprocess.TimeoutExpired(args,kw.get('timeout',90))
            if profile!=key+'_no_report': report.write_text('Autotest terminé : code 0',encoding='utf-8')
            if not source and profile=='source_mutation': (root/'app.py').write_text('# modified while building')
            return subprocess.CompletedProcess(args,1 if profile==key+'_exit' else 0,b'')
        def execute(args,r,env,timeout,cancel,**kw):
            check(Path(args[1]).name=='build_windows.py','wrong ODK mode'); out=io.StringIO(); t=time.perf_counter(); code=0
            with contextlib.redirect_stdout(out),contextlib.redirect_stderr(out), (root/'BUILD_LOG.txt').open('w',encoding='utf-8') as log:
                try:
                    with b.build_lock(root):
                        with patch.object(b,'os',WinOS(profile=='publish_locked')),patch.object(b,'run_stage',side_effect=stage),patch.object(b,'parallel_preflight_enabled',return_value=parallel),patch.object(c,'inventory',side_effect=inventory),patch.object(b.subprocess,'run',side_effect=run_selftest):
                            code=b.build(log,root,progress_path=Path(env['ORBIT_BUILD_PROGRESS']))
                except RuntimeError as exc:
                    code=1; log.write(str(exc)); print(str(exc))
            return ('OK' if code==0 else 'ECHEC'),code,out.getvalue(),round(time.perf_counter()-t,3)
        with patch.object(odk,'os',WinOS()),patch.object(odk,'execute',side_effect=execute),contextlib.redirect_stdout(io.StringIO()):
            report=odk.run(root,mode='setup')
        ok=profile in SUCCESS; expected='OK' if ok else 'ECHEC'
        check(report['status']==expected,f'expected {expected}, got {report["status"]}: {report["steps"]}')
        check(previous.read_bytes()==(payload if ok else old),'incorrect EXE publication/rollback')
        check(report['finished'],'unfinished report'); check(report['report_bundle_ready'],'report bundle not ready')
        check(json.loads((root/odk.REPORT).read_text())==report,'report mismatch')
        check((root/odk.SETUP_REPORT).is_file()==ok,'invalid success report')
        step=report['steps'][0]; check(step['id']=='build','unexpected step')
        if ok:
            m=step['metrics']; check(report['exe_matches_last_setup'] is True,'EXE mismatch'); check(report['exe_sha256']==hashlib.sha256(payload).hexdigest(),'bad hash')
            check(m.get('dependencies_reused')==int(profile!='cold'),'dependencies reuse mismatch')
            check(m.get('pyinstaller_cache_reused')==int(profile in ('warm_cache','changed_source')),'cache reuse mismatch')
            check(m.get('analysis_cache_reused')==int(profile=='warm_cache'),'analysis cache mismatch')
            check(m.get('preflight_parallel')==int(parallel),'parallel flag mismatch')
            check(all(k in m for k in ('build_env_s','build_deps_s','build_tests_s','build_source_probe_s','build_pack_s','build_exe_probe_s','build_publish_s')),'missing timing')
        else:
            check(report['exe_matches_last_setup'] is None,'unexpected matching old exe')
            if profile in ('pack_fail','missing_exe','bad_pe','exe_exit','exe_no_report','exe_timeout','source_mutation','publish_locked'):
                check(not (root/'.build'/'cache-ready.json').exists(),'failed build marked cache valid')
        check('Compilation PyInstaller' not in calls if profile in ('venv_fail','install_fail','tests_fail','source_exit','source_no_report','source_timeout') else True,'packaging despite failed gate')
        return {'profile':profile,'iteration':i,'parallel':parallel,'expected':expected,'observed':report['status'],'passed':True,'elapsed_s':time.perf_counter()-start,'simulated_build_s':step['elapsed_s']}

results=[]; t0=time.perf_counter()
for i in range(a.repeats):
    for profile in PROFILES:
        t=time.perf_counter()
        try: result=scenario(profile,i)
        except Exception as exc: result={'profile':profile,'iteration':i,'parallel':i%2==0,'passed':False,'error':str(exc),'elapsed_s':time.perf_counter()-t}
        results.append(result)
    if (i+1)%5==0: print(f'{len(results)} scenarios; {sum(not r["passed"] for r in results)} failures',flush=True)
summary={'platform':sys.platform,'native_windows_builds':0,'simulated_external_commands':['venv','pip inventory/install/check','unit test subprocess','PyInstaller','Qt/EXE selftest'],'source':'BIS.3 ENGINE3 RC2','scenario_count':len(results),'passed':sum(r['passed'] for r in results),'failed':sum(not r['passed'] for r in results),'wall_s':time.perf_counter()-t0,'by_profile':{x:{'count':sum(r['profile']==x for r in results),'failed':sum(r['profile']==x and not r['passed'] for r in results)} for x in PROFILES},'results':results}
Path(a.out).write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8'); print({k:v for k,v in summary.items() if k not in ('results','by_profile')}); sys.exit(bool(summary['failed']))
