"""Reproducible bounded analysis benchmark. Synthetic data only."""
import argparse
from datetime import date, datetime
import json
from pathlib import Path
import sqlite3
import statistics
import sys
import tempfile
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from orbit.core import intelligence, storage
from orbit.core.db import connection
from orbit.collectors import sources, live


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--rows',type=int,default=1000000); args=p.parse_args()
    if not 10000<=args.rows<=1000000: p.error('10000–1000000 rows')
    with tempfile.TemporaryDirectory(prefix='orbit-intelligence-') as tmp:
        db=Path(tmp)/'synthetic.db'; storage.migrate_db(db)
        anchor=datetime(2026,12,8,12).timestamp()
        with connection(db) as con:
            con.executemany('INSERT INTO events(shortcut_path,event_time,source,category,target_path,display_name) VALUES(?,?,?,?,?,?)',
                ((f'fixture:{i}',anchor-(i%1209600),live.SOURCE,live.APP,f'C:\\Synthetic\\{i%50}.exe',f'{i%50}.exe') for i in range(args.rows)))
        results={}
        for query in ('tout 7 jours','jeux 7 jours','tout 2026-12-08'):
            req=intelligence.parse(query,date(2026,12,8)); samples=[]; expected=None
            for _ in range(3):
                start=time.perf_counter(); result=intelligence.investigate(db,req); samples.append(round((time.perf_counter()-start)*1000,3))
                if expected is not None and result!=expected: raise AssertionError('Non-reproducible snapshot')
                expected=result
            cur=result['current']; results[query]={'median_ms':statistics.median(samples),'samples_ms':samples,'records':cur['records'],'limited':cur['limited']}
            if query.startswith('jeux'): assert cur['records']==0 and not cur['limited']
            else: assert cur['records']==10000 and cur['limited']
        with connection(db,readonly=True) as con:
            assert con.execute('PRAGMA quick_check').fetchall()==[('ok',)]
            assert con.execute('SELECT count(*) FROM events').fetchone()[0]==args.rows
        print(json.dumps({'rows':args.rows,'sqlite':sqlite3.sqlite_version,'results':results,'integrity':'ok'},ensure_ascii=False,indent=2))
if __name__=='__main__': main()
