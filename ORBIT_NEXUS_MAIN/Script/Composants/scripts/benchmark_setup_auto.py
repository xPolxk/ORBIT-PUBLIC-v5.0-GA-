"""Measure the real file/hash/routing operations with a 128 MiB fake native runtime.
No Windows, real PyInstaller, Qt, or native qualification is performed.
"""
import argparse
import contextlib
import io
import json
import shutil
import statistics
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import Mock
ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))
from scripts import setup_auto as a, setup_modular as m
from scripts.odk_core.build_progress import BuildProgress
from scripts.odk_core.report import atomic_json
from scripts.rd_modulaire import payload
from tests.test_setup_auto import pe


def fake_build(root,python,work,log,wanted):
    dest=work/'native'; dest.mkdir(); (dest/m.EXE).write_bytes(pe()); (dest/'_internal').mkdir()
    with (dest/'_internal/python.dll').open('wb') as f:
        block=b'\x87'*1024**2
        for _ in range(128): f.write(block)
    atomic_json(dest/payload.RUNTIME,m.runtime_manifest(dest,wanted)); return dest


def deploy(root, *, trusted=False, seed=None):
    return m.deploy(root,io.StringIO(),BuildProgress(),trusted=trusted,seed=seed,build_fn=fake_build,
                    prepare_fn=Mock(return_value='python'),qualify_fn=Mock(return_value={'tests':27,'skipped':0}),source_fn=Mock(),probe_fn=Mock())


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--out',type=Path,required=True);parser.add_argument('--repeats',type=int,default=10);args=parser.parse_args()
    results={'unchanged':[],'update_with_simulated_producer_receipt':[]}
    with tempfile.TemporaryDirectory(prefix='orbit-setup-bench-') as tmp,contextlib.redirect_stdout(io.StringIO()):
        root=Path(tmp)/'ORBIT';root.mkdir()
        for name in ('app.py','requirements.txt','requirements-odk.txt'):shutil.copyfile(ROOT/name,root/name)
        for name in ('orbit','scripts','tests'):shutil.copytree(ROOT/name,root/name,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
        deploy(root)
        def child(r,route,seed,trusted):
            info=deploy(r,trusted=trusted,seed=seed);atomic_json(r/m.REPORT,{'status':'OK',**info});return 0
        for i in range(args.repeats):
            start=time.perf_counter(); assert a.run(root,runner=Mock(side_effect=AssertionError('unexpected build')))==0
            results['unchanged'].append(time.perf_counter()-start)
            with (root/'app.py').open('a') as f:f.write(f'\n# benchmark revision {i}\n')
            atomic_json(root/m.EXPORT,m.receipt_for(m.identity(root),{'tests':27,'skipped':0}))
            start=time.perf_counter();assert a.run(root,trusted=True,runner=child)==0
            results['update_with_simulated_producer_receipt'].append(time.perf_counter()-start)
    summary={'platform':sys.platform,'native_windows_builds':0,'fixture_runtime_mib':128,'repeats':args.repeats,
             'simulation':'native PE/DLL fixture; producer receipt, source tests, Qt and native probe simulated; real source/harness hashing, staging, activation, locking, reporting',
             'results':{k:{'min_s':min(v),'median_s':statistics.median(v),'max_s':max(v),'samples_s':v} for k,v in results.items()}}
    args.out.write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8');print(json.dumps(summary,ensure_ascii=False))

if __name__=='__main__':main()
