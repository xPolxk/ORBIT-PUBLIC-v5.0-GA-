"""Compare Chrome preparation CPU/peak Python allocation, synthetic data only.
Usage: python scripts/qualify_resource_cost.py --baseline /path/to/trusted/beta3
The baseline folder must contain orbit/. No real profile is inspected.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import statistics
import subprocess
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[1]
CHILD=r'''
import hashlib,json,sys,time,tracemalloc,threading,inspect
from pathlib import Path
from orbit.collectors import details, sources
from orbit.core import storage, privacy, worker, history_reader, reference_sync, analytics
root=Path(sys.argv[1]); trace=sys.argv[2]=='trace'
storage.ensure_db()
base=threading.active_count()
# Same topology as attach_worker; only the normal history read is requested.
opts={'lazy':True} if 'lazy' in inspect.signature(worker.SerialWorker).parameters else {}
writer=worker.SerialWorker(); chrome=worker.SerialWorker(**opts); process=worker.SerialWorker(**opts)
history=history_reader.LatestReader(lambda *_:1); analysis=history_reader.LatestReader(analytics.query_view); reference=reference_sync.ReferenceReader()
history.request('synthetic')
deadline=time.monotonic()+3
while history.busy and time.monotonic()<deadline:
    history.poll(); time.sleep(.005)
assert not history.busy
threads=threading.active_count()-base
for w in (writer,chrome,process,history,analysis,reference): assert w.close()
if trace: tracemalloc.start()
a=time.process_time(); start=time.monotonic()
p=details.prepare_chrome(storage.DB_PATH,root/'History',privacy.Rules(),limit=12000,cache=details.ChromeCache())
cpu=time.process_time()-a; wall=time.monotonic()-start
peak=tracemalloc.get_traced_memory()[1] if trace else None
if trace: tracemalloc.stop()
rss=None
if sys.platform.startswith('linux'):
    import resource
    rss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024
assert p.batch.found==12000 and p.batch.limited and p.batch.ignored==0
assert {r[1] for r in p.batch.rows}=={'https://synthetic.test'}
assert p.next_before is not None
print(json.dumps({'cpu_s':cpu,'wall_s':wall,'python_peak_mib':None if peak is None else peak/1024**2,'rss_peak_mib':rss,'threads':threads,'batch_sha256':hashlib.sha256(repr(p.batch).encode()).hexdigest(),'cursor':p.next_before,'fingerprint':p.fingerprint}))
for handler in list(sources.logger.handlers): sources.logger.removeHandler(handler); handler.close()
'''

def run(baseline):
    roots={'avant':baseline.resolve(),'apres':ROOT}
    for path in roots.values():
        if not (path/'orbit'/'collectors'/'details.py').is_file(): raise ValueError('Dossier source ORBIT requis.')
    with tempfile.TemporaryDirectory(prefix='orbit-resource-qualification-') as tmp:
        root=Path(tmp); source=root/'History'; stamp=11644473600000000+1700000000000000
        con=sqlite3.connect(source)
        try:
            con.executescript('CREATE TABLE urls(id INTEGER PRIMARY KEY,url TEXT); CREATE TABLE visits(id INTEGER PRIMARY KEY,url INTEGER,visit_time INTEGER,transition INTEGER);')
            con.executemany('INSERT INTO urls VALUES(?,?)',((i,'https://synthetic.test/'+str(i)+'/'+'x'*2048+'?token=fake') for i in range(1,201)))
            con.executemany('INSERT INTO visits VALUES(?,?,?,0)',((i,1+i%200,stamp) for i in range(1,12002)))
            con.commit()
        finally: con.close()
        original=hashlib.sha256(source.read_bytes()).hexdigest()
        samples={k:[] for k in roots}; traced={}
        for mode,order in [('normal',['avant','apres']),('normal',['apres','avant']),('normal',['avant','apres']),('trace',['apres','avant'])]:
            for k in order:
                with tempfile.TemporaryDirectory(dir=root,prefix='data-') as profile:
                    env=dict(os.environ,APPDATA=profile,LOCALAPPDATA=profile,PYTHONUTF8='1',PYTHONPATH=str(roots[k]))
                    result=subprocess.run([sys.executable,'-c',CHILD,str(root),mode],cwd=roots[k],env=env,capture_output=True,text=True,check=True,timeout=90)
                    data=json.loads(result.stdout.strip().splitlines()[-1])
                    if mode=='trace': traced[k]=data
                    else: samples[k].append(data)
        assert hashlib.sha256(source.read_bytes()).hexdigest()==original
        all_runs=[*samples['avant'],*samples['apres'],*traced.values()]
        for field in ('batch_sha256','cursor','fingerprint'):
            assert all(x[field]==all_runs[0][field] for x in all_runs),field
        result={'python':sys.version.split()[0],'sqlite':sqlite3.sqlite_version,'visits':12001,'page':12000,'url_path_chars':2048,'source_unchanged':True,'identical_batches_cursors_fingerprints':True,'samples':samples,'tracemalloc_single_run':traced,'medians':{k:{field:statistics.median(v[field] for v in rows) for field in ('cpu_s','wall_s','rss_peak_mib') if rows[0][field] is not None} for k,rows in samples.items()}}
        print(json.dumps(result,ensure_ascii=False,indent=2))

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__); parser.add_argument('--baseline',required=True,type=Path); run(parser.parse_args().baseline)
