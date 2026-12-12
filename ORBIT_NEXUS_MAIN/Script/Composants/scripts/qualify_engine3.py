"""Compare ENGINE 3 against a trusted RC1 source folder, synthetic data only."""
import argparse
from datetime import datetime, date
import importlib.util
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
from orbit.collectors import live, details


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--baseline',type=Path,required=True); p.add_argument('--rows',type=int,default=1000000); args=p.parse_args()
    if not 1000<=args.rows<=1000000: p.error('1000–1000000')
    spec=importlib.util.spec_from_file_location('engine3_baseline',args.baseline/'orbit/core/intelligence.py'); old=importlib.util.module_from_spec(spec); sys.modules[spec.name]=old; spec.loader.exec_module(old)
    with tempfile.TemporaryDirectory(prefix='orbit-engine3-') as tmp:
        db=Path(tmp)/'synthetic.db'; storage.migrate_db(db); anchor=datetime(2026,12,9,12).timestamp()
        def fixture(i):
            if i%2: src,cat,path,name=live.SOURCE,live.APP,r'C:\Synthetic\app.exe','app.exe'
            else: src,cat,path,name=details.CHROME,details.CAT_WEB,'https://example.com','example'
            return str(i),anchor-i,src,cat,path,name
        with connection(db) as con:
            con.executemany('INSERT INTO events(shortcut_path,event_time,source,category,target_path,display_name) VALUES(?,?,?,?,?,?)',(fixture(i) for i in range(args.rows)))
        samples={'rc1':[],'engine3':[]}; count=None
        for i in range(3):
            results={}
            for name,mod in ([('rc1',old),('engine3',intelligence)] if i%2==0 else [('engine3',intelligence),('rc1',old)]):
                req=mod.parse('tout 7 jours',date(2026,12,9)); t=time.perf_counter(); result=mod.investigate(db,req); samples[name].append(time.perf_counter()-t)
                if name=='engine3':
                    count=sum(x['count'] for x in result['current']['associations']['pairs']); assert count==9999 if args.rows>=10000 else count==args.rows-1
                    for period in ('current','previous'):
                        if result[period] is not None: result[period].pop('associations')
                results[name]=(result['current'],result['previous'])
            assert results['rc1']==results['engine3']
        with connection(db,readonly=True) as con:
            assert con.execute('PRAGMA quick_check').fetchall()==[('ok',)]
            assert con.execute('SELECT count(*) FROM events').fetchone()[0]==args.rows
        print(json.dumps({'rows':args.rows,'sqlite':sqlite3.sqlite_version,'sample_limit':intelligence.MAX_ROWS,'samples_seconds':samples,'median_seconds':{k:statistics.median(v) for k,v in samples.items()},'associations':count,'legacy_results_identical':True,'integrity':'ok'},indent=2))
if __name__=='__main__': main()
