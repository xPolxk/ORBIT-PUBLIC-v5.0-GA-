"""Repeated routing/fault scenarios for unified SETUP; fake Windows native binaries only."""
import argparse
import contextlib
import io
import json
import random
import sys
import time
import unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))
from tests.test_setup_auto import AutoTests


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--repeats',type=int,default=40);p.add_argument('--out',type=Path,required=True);args=p.parse_args()
    if args.repeats<1: p.error('repeats must be positive')
    names=unittest.defaultTestLoader.getTestCaseNames(AutoTests); results=[]; started=time.monotonic()
    for i in range(args.repeats):
        order=names[:];random.Random(i+3921).shuffle(order)
        for name in order:
            start=time.monotonic();result=unittest.TestResult()
            with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()): AutoTests(name).run(result)
            success=result.wasSuccessful() and result.testsRun==1 and not result.skipped
            results.append({'scenario':name,'iteration':i,'passed':success,'elapsed_s':time.monotonic()-start,'errors':[str(v) for _,v in result.failures+result.errors]})
        if (i+1)%5==0:print(f'{len(results)} scenarios; {sum(not x["passed"] for x in results)} failures',flush=True)
    summary={'platform':sys.platform,'native_windows_builds':0,'distinct_scenarios':len(names),'scenario_count':len(results),'passed':sum(x['passed'] for x in results),'failed':sum(not x['passed'] for x in results),'wall_s':time.monotonic()-started,'results':results}
    args.out.write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8');print({k:v for k,v in summary.items() if k!='results'});return int(bool(summary['failed']))

if __name__=='__main__':sys.exit(main())
