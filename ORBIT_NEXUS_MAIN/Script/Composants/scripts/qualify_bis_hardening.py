"""Deterministic qualification of ENGINE 3 on synthetic data only.
No external service, real user profile or installed collector is read.
"""
import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
import json
import os
from pathlib import Path
import random
import sqlite3
import statistics
import sys
import tempfile
import threading
import time
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def fuzz(trials, seed=30102):
    from orbit.core import correlation, explorer
    from orbit.collectors import sources, live, details
    rng=random.Random(seed)
    t=datetime(2026,12,9,12).timestamp()
    options=[explorer.explain(src,cat,t) for src,cat in (
        (live.SOURCE,live.APP),(details.CHROME,details.CAT_WEB),
        (details.EDGE,details.CAT_WEB),(details.FIREFOX,details.CAT_WEB),
        (details.STEAM,details.CAT_GAME),(details.VLC,details.CAT_MEDIA),
        (details.SYSTEM,details.CAT_SYSTEM),(sources.SRC_RECENT_LNK,sources.CAT_APP),
        (sources.SRC_RECENTDOCS,sources.CAT_FILE_OPENED),('unqualified','unknown'))]
    total=0
    for trial in range(trials):
        rows=[]; stamp=t; actual=correlation.Associations(); expected=defaultdict(list)
        for rid in range(rng.randrange(1,151)):
            stamp-=rng.choice([0,0,.001,1,30,119,120,121,3600]); e=rng.choice(options)
            if e.evidence_class in ('O','D','I') and e.source_id!='other':
                seen=set()
                for j,prior,other in reversed(rows):
                    if prior-stamp>correlation.WINDOW_SECONDS: break
                    if other.evidence_class not in ('O','D','I') or other.source_id in (e.source_id,'other') or other.source_id in seen: continue
                    seen.add(other.source_id); key=tuple(sorted((e.source_id,other.source_id)))
                    expected[key].append(dict(older_id=rid,newer_id=j,older_source=e.source_id,newer_source=other.source_id,older_class=e.evidence_class,newer_class=other.evidence_class,delta_seconds=prior-stamp))
            rows.append((rid,stamp,e)); actual.observe(rid,stamp,e)
        want=[dict(sources=list(k),count=len(v),examples=v[:correlation.MAX_EXAMPLES]) for k,v in sorted(expected.items(),key=lambda x:(-len(x[1]),x[0]))[:correlation.MAX_PAIRS]]
        if actual.report()!={'window_seconds':correlation.WINDOW_SECONDS,'pair_types':len(expected),'pairs':want}:
            raise AssertionError(f'Oracle mismatch trial {trial}')
        total+=len(rows)
    return {'scenarios':trials,'events':total,'seed':seed,'oracle':'exact counts, examples, classes, timestamps, ranking and truncation'}


def benchmark(rows):
    from orbit.core import intelligence, storage, history
    from orbit.core.db import connection
    from orbit.core.privacy import Rules
    from orbit.collectors import live, details
    with tempfile.TemporaryDirectory(prefix='orbit-bis-battery-') as tmp:
        db=Path(tmp)/'synthetic.db'; storage.migrate_db(db)
        t=datetime(2026,12,9,12).timestamp(); day=date(2026,12,9)
        cases=[(live.SOURCE,live.APP,r'C:\Synthetic\fixture.exe','fixture.exe'),(details.CHROME,details.CAT_WEB,'https://example.test','fixture'),(details.STEAM,details.CAT_GAME,'','jeu')]
        with connection(db) as con:
            con.executemany('INSERT INTO events(shortcut_path,event_time,source,category,target_path,display_name) VALUES(?,?,?,?,?,?)',((str(i),t-(i%1209600),*cases[i%3]) for i in range(rows)))
        req=intelligence.parse('tout 7 jours',day); timings={'graph':[],'aggregate_only':[]}; expected=None
        for i in range(5):
            for graph in ((True,False) if i%2==0 else (False,True)):
                start=time.perf_counter(); result=intelligence.aggregate(intelligence.investigate(db,req,graph=graph)); elapsed=time.perf_counter()-start
                timings['graph' if graph else 'aggregate_only'].append(elapsed)
                if expected is None: expected=result
                elif result!=expected: raise AssertionError('Aggregate mismatch')
        filtered=intelligence.investigate(db,req,rules=Rules.parse('app:fixture.exe\napp:chrome.exe'))['current']
        assert set(filtered['sources'])<= {'steam'} and not filtered['associations']['pairs']
        attempts=[0]
        def stop(): attempts[0]+=1; return attempts[0]>5
        try: intelligence.investigate(db,req,cancelled=stop)
        except history.QueryCancelled: pass
        else: raise AssertionError('Cancellation ignored')
        assert intelligence.aggregate(intelligence.investigate(db,req))==expected
        with connection(db,readonly=True) as con:
            assert con.execute('PRAGMA quick_check').fetchall()==[('ok',)]
            assert con.execute('SELECT count(*) FROM events').fetchone()[0]==rows
        return {'rows':rows,'samples_s':timings,'median_s':{k:statistics.median(v) for k,v in timings.items()},'aggregate_equal':True,'privacy':True,'cancel_and_retry':True,'integrity':'ok'}


def concurrent_snapshot():
    """Two readers against 100 atomic writes, with equal current/prior counts."""
    from orbit.core import intelligence, storage
    from orbit.core.db import connection
    from orbit.collectors import live
    with tempfile.TemporaryDirectory(prefix='orbit-bis-wal-') as tmp:
        db=Path(tmp)/'synthetic.db'; storage.migrate_db(db)
        with connection(db) as con: assert con.execute('PRAGMA journal_mode=WAL').fetchone()[0]=='wal'
        start=threading.Barrier(3); finished=threading.Event()
        req=intelligence.parse('tout 2026-12-09',date(2026,12,9))
        now=datetime(2026,12,9,12).timestamp(); prior=datetime(2026,12,8,12).timestamp()
        def writer():
            try:
                start.wait(timeout=10)
                with connection(db) as con:
                    for i in range(100):
                        with con:
                            con.executemany('INSERT INTO events(shortcut_path,event_time,source,category) VALUES(?,?,?,?)',[(str(i)+'a',now,live.SOURCE,live.APP),(str(i)+'b',prior,live.SOURCE,live.APP)])
                        time.sleep(.002)
            finally: finished.set()
        def reader():
            start.wait(timeout=10); previous=0; observed=0
            for _ in range(60):
                active=not finished.is_set()
                r=intelligence.investigate(db,req,graph=False)
                count=r['current']['records']; assert count==r['previous']['records'] and previous<=count<=100
                previous=count; observed+=int(active and 0<count<100)
                time.sleep(.001)
            return observed
        with ThreadPoolExecutor(max_workers=3) as pool:
            w=pool.submit(writer); readers=[pool.submit(reader) for _ in range(2)]
            w.result(timeout=30); overlap=sum(r.result(timeout=30) for r in readers)
        assert overlap>0, 'Concurrent reads not exercised'
        with connection(db,readonly=True) as con:
            assert con.execute('PRAGMA quick_check').fetchall()==[('ok',)]
            assert con.execute('SELECT count(*) FROM events').fetchone()[0]==200
        return {'atomic_writes':100,'snapshots':120,'observed_intermediate_snapshots':overlap,'integrity':'ok','exact_snapshot':True}


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--rows',type=int,default=1000000); p.add_argument('--scenarios',type=int,default=2000); a=p.parse_args()
    if not 10000<=a.rows<=1000000 or not 1<=a.scenarios<=10000: p.error('rows 10000–1000000; scenarios 1–10000')
    # Imports initialize a rotating logger. Isolate even that logger, not just
    # the synthetic databases; never use the real profile directory.
    with tempfile.TemporaryDirectory(prefix='orbit-bis-profile-') as tmp:
        previous={key:os.environ.get(key) for key in ('APPDATA','LOCALAPPDATA')}
        os.environ.update(APPDATA=tmp,LOCALAPPDATA=tmp)
        try:
            print(json.dumps({'python':sys.version.split()[0],'sqlite':sqlite3.sqlite_version,'fuzz':fuzz(a.scenarios),'benchmark':benchmark(a.rows),'concurrency':concurrent_snapshot()},ensure_ascii=False,indent=2))
        finally:
            import logging
            logger=logging.getLogger('WindowsActivityExplorer.sources')
            for handler in list(logger.handlers): logger.removeHandler(handler); handler.close()
            for key,value in previous.items():
                if value is None: os.environ.pop(key,None)
                else: os.environ[key]=value
if __name__=='__main__': main()
