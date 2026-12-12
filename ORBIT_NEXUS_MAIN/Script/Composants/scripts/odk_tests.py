"""Run the existing suite once; optionally measure coverage in the same run."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[1]

def main():
    if importlib.util.find_spec('coverage') is None:
        return subprocess.call([sys.executable,str(ROOT/'scripts/run_tests.py')],cwd=ROOT)
    with tempfile.TemporaryDirectory(prefix='odk-coverage-') as tmp:
        env=dict(os.environ,COVERAGE_FILE=str(Path(tmp)/'coverage.data'))
        for name in ('LOCALAPPDATA','APPDATA','TEMP','TMP','TMPDIR'):
            dest=Path(tmp)/name; dest.mkdir(); env[name]=str(dest)
        env.pop('PYTHONPATH',None); env.pop('PYTHONHOME',None)
        args=[sys.executable,'-m','coverage','run','--branch','--source=orbit,scripts.odk_core','--concurrency=thread','-m','unittest','discover','-s','tests','-t','.','-v']
        code=subprocess.call(args,cwd=ROOT,env=env)
        if code: return code
        out=Path(tmp)/'coverage.json'
        code=subprocess.call([sys.executable,'-m','coverage','json','-o',str(out)],cwd=ROOT,env=env)
        if code: return code
        data=json.loads(out.read_text(encoding='utf-8'))['files']
        for prefix,line_key,branch_key in [('orbit/','coverage_lines_pct','coverage_branches_pct'),('orbit/core/','coverage_core_lines_pct',None),('scripts/odk_core/','coverage_odk_lines_pct',None)]:
            items=[v['summary'] for k,v in data.items() if k.replace('\\','/').startswith(prefix)]
            for key,covered,total in [(line_key,'covered_lines','num_statements'),(branch_key,'covered_branches','num_branches')]:
                denominator=sum(x.get(total,0) for x in items)
                if key and denominator: print(f'{key}: {100*sum(x.get(covered,0) for x in items)/denominator:.2f}')
    return 0

if __name__=='__main__': raise SystemExit(main())
