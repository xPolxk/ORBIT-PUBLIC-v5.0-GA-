"""Isolated full suite; setup can execute independent modules in parallel."""
import argparse
import ast
from concurrent.futures import ThreadPoolExecutor
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path: sys.path.insert(0,str(ROOT))
from scripts.odk_core.report import unittest_summary


def module_groups(root,workers):
    folder=root/'tests'
    paths=sorted(folder.rglob('test*.py'),key=lambda p:(-p.stat().st_size,p.as_posix()))
    # Nested discovery or a custom load_tests hook needs standard unittest semantics.
    if any(p.parent!=folder for p in paths): return []
    try:
        for p in [*paths,folder/'__init__.py']:
            if p.is_file() and any(isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)) and node.name=='load_tests' for node in ast.parse(p.read_text(encoding='utf-8-sig')).body): return []
    except (OSError,SyntaxError,UnicodeError): return []
    groups=[[] for _ in range(min(workers,len(paths)))]; weights=[0]*len(groups)
    for path in paths:
        i=min(range(len(groups)),key=lambda i:weights[i])
        groups[i].append('.'.join(path.relative_to(root).with_suffix('').parts)); weights[i]+=path.stat().st_size
    return [sorted(group) for group in groups]


def run_group(root,modules=None,capture=False,quiet=False):
    with tempfile.TemporaryDirectory(prefix='orbit-tests-') as tmp:
        env=os.environ.copy()
        for name in ('LOCALAPPDATA','APPDATA','TEMP','TMP','TMPDIR'):
            path=Path(tmp)/name; path.mkdir(); env[name]=str(path)
        env.pop('PYTHONPATH',None); env.pop('PYTHONHOME',None)
        env.update(PYTHONUTF8='1',PYTHONIOENCODING='utf-8')
        verbosity='-q' if quiet else '-v'
        args=[sys.executable,'-m','unittest']+([verbosity,*modules] if modules is not None else ['discover','-s','tests','-t','.',verbosity])
        return subprocess.run(args,cwd=root,env=env,stdout=subprocess.PIPE if capture else None,
                              stderr=subprocess.STDOUT if capture else None,encoding='utf-8',errors='replace')


def parallel(root,workers,quiet=False):
    groups=module_groups(root,workers)
    if len(groups)<2: return run_group(root,quiet=quiet).returncode
    started=time.monotonic(); print(f'Suite complète : {len(groups)} processus isolés',flush=True)
    with ThreadPoolExecutor(max_workers=len(groups)) as pool:
        results=list(pool.map(lambda group:run_group(root,group,True,quiet=quiet),groups))
    counts={}; successful=True
    for result in results:
        print(result.stdout,flush=True); parsed=unittest_summary(result.stdout)
        if parsed is None or not parsed[0] or result.returncode: successful=False
        if parsed is not None:
            for k,v in parsed[1].items(): counts[k]=counts.get(k,0)+v
    if not successful or counts.get('tests',0)<=0:
        print('ODK_PARALLEL_INCOMPLETE',flush=True)
        print('Échec ou preuve manquante dans un groupe ; compilation refusée.',flush=True); return 1
    print(f"Ran {counts['tests']} tests in {time.monotonic()-started:.3f}s\n",flush=True)
    labels={'skipped':'skipped','expected_failures':'expected failures'}
    extras=', '.join(f'{label}={counts[key]}' for key,label in labels.items() if counts.get(key))
    print('OK'+(f' ({extras})' if extras else ''),flush=True); return 0


def worker_count(environ=None,cpu_count=None):
    environ=os.environ if environ is None else environ
    cpu_count=(os.cpu_count() or 1) if cpu_count is None else max(1,cpu_count)
    if environ.get('ORBIT_SETUP_SERIAL')=='1': return 1
    default=min(6,max(1,cpu_count//2))
    try: requested=int(environ.get('ORBIT_SETUP_WORKERS',default))
    except (ValueError,TypeError): return default
    return max(1,min(12,cpu_count,requested))


if __name__=='__main__':
    parser=argparse.ArgumentParser(); parser.add_argument('--parallel',action='store_true'); parser.add_argument('--quiet',action='store_true'); args=parser.parse_args()
    workers=worker_count()
    sys.exit(parallel(ROOT,workers,quiet=args.quiet) if args.parallel and workers>1 else run_group(ROOT,quiet=args.quiet).returncode)
