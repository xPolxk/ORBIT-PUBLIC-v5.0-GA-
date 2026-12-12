"""Paired benchmark on synthetic traces; compare exact outputs with trusted local baseline."""
import argparse
from datetime import date
import importlib.util
import json
import os
from pathlib import Path
import statistics
import sys
import tempfile
import time

ROOT=Path(__file__).resolve().parents[1]

def load(name,path):
    spec=importlib.util.spec_from_file_location(name,path)
    mod=importlib.util.module_from_spec(spec); sys.modules[name]=mod; spec.loader.exec_module(mod)
    return mod

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline',type=Path,required=True)
    parser.add_argument('--rows',type=int,default=1000000)
    args=parser.parse_args()
    if not 10000<=args.rows<=1000000: parser.error('10000–1000000 rows')
    sys.path.insert(0,str(ROOT))
    with tempfile.TemporaryDirectory(prefix='orbit-engine-rc1-') as tmp:
        os.environ['APPDATA']=os.environ['LOCALAPPDATA']=tmp
        from orbit.core import history,explorer,storage
        from orbit.core.db import connection
        from orbit.collectors import sources,live
        old_h=load('baseline_history',args.baseline/'orbit/core/history.py')
        old_e=load('baseline_explorer',args.baseline/'orbit/core/explorer.py')
        db=Path(tmp)/'synthetic.db'; storage.migrate_db(db)
        now=1800000000
        with connection(db) as con:
            con.executemany(sources._INSERT_SQL,((f'fake:{i}',f'C:/Synthetic/{i%10000}.txt',f'{i%10000}.txt',0 if i%101==0 else now-i%7200, live.SOURCE if i%3==0 else sources.SRC_RECENT_LNK,sources.REL_MEDIUM,live.APP if i%3==0 else sources.CAT_FILE_OPENED,'synthetic') for i in range(args.rows)))
        report={}
        def compare(label, funcs, reset=lambda:None):
            times=[[],[]]; expected=None
            for i in range(3):
                for j in ((0,1) if i%2==0 else (1,0)):
                    reset(); start=time.perf_counter(); result=funcs[j](); times[j].append(time.perf_counter()-start)
                    if expected is None: expected=result
                    if result!=expected: raise AssertionError('Difference: '+label)
            med=list(map(statistics.median,times)); report[label]={'before_s':med[0],'after_s':med[1],'gain_pct':100*(1-med[1]/med[0]),'samples_s':times,'equal':True}
        compare('coverage',[lambda m=m:m.coverage(db,history.Filters(),date(2026,12,10),now=now) for m in (old_e,explorer)])
        ids=list(range(1, min(args.rows,50000)+1)); expected_ids=None
        def reset():
            with connection(db) as con: con.execute('UPDATE events SET manual_archived=0 WHERE manual_archived=1')
        def arch(m):
            n=m.archive_recent(db,ids,now=now)
            with connection(db,readonly=True) as con: actual=con.execute('SELECT id FROM events WHERE manual_archived=1 ORDER BY id').fetchall()
            assert n==len(actual); return actual
        compare('archive_50000',[lambda m=m:arch(m) for m in (old_h,history)],reset)
        reset()
        for label,kwargs in [('rare',{'term':'9999.txt'}),('unicode_absent',{'term':'Éléphant'}),('deep',{})]:
            compare(label,[lambda m=m:m.query_page(db,m.Filters(**kwargs),10**6 if label=='deep' else 0,today=date(2026,12,10),now=now,include_ids=True) for m in (old_h,history)])
        with connection(db,readonly=True) as con:
            assert con.execute('PRAGMA quick_check').fetchall()==[('ok',)]
            assert con.execute('SELECT count(*) FROM events').fetchone()[0]==args.rows
        for handler in list(sources.logger.handlers): sources.logger.removeHandler(handler); handler.close()
        print(json.dumps({'rows':args.rows,'synthetic':True,'integrity':'ok','results':report},indent=2))
if __name__=='__main__': main()
