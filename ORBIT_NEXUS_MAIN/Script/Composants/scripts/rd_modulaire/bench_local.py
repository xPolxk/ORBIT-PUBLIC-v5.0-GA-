"""Reproducible local R&D benchmark; no Windows/Qt claims. Writes only a numeric JSON to stdout."""
import argparse
import json
import shutil
import statistics
import sys
import tempfile
import time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path: sys.path.insert(0,str(ROOT))
from scripts.rd_modulaire import payload as p


def benchmark(trials):
    times=[]
    with tempfile.TemporaryDirectory() as tmp:
        tmp=Path(tmp); source=tmp/'source'; source.mkdir(); runtime=tmp/'runtime'; runtime.mkdir()
        for name in ('app.py','requirements.txt'): shutil.copy2(ROOT/name,source/name)
        shutil.copytree(ROOT/'orbit',source/'orbit',ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
        files=p.read_files(source,source=True); size=sum(map(len,files.values())); original=(source/'app.py').read_bytes()
        (runtime/p.RUNTIME).write_bytes(p.canonical({'format':1,'dependency_contract':p.contract(files)}))
        for i in range(trials):
            (source/'app.py').write_bytes(original+f'\n# R&D trial {i}\n'.encode()); t=time.monotonic()
            p.update(source,runtime,lambda *_: None)
            times.append(round(time.monotonic()-t,4))
    return {'scope':'source syntax/bytecode generation, file staging, verification and atomic pointer; native probe mocked',
            'files':len(files),'source_bytes':size,'trials_s':times,'median_s':statistics.median(times),'max_s':max(times)}

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__); parser.add_argument('--trials',type=int,default=7); args=parser.parse_args()
    if not 1<=args.trials<=100: parser.error('1 à 100 essais')
    print(json.dumps(benchmark(args.trials),indent=2))
