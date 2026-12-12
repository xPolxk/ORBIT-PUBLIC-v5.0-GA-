"""Paired exact comparison of BIS aggregate/graph reports on synthetic data.
Pass a trusted local BIS.6 source directory. No real history is opened.
"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import statistics
import sys
import tempfile
import time
from datetime import date, datetime
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--baseline',required=True,type=Path)
    p.add_argument('--rows',type=int,default=1000000)
    p.add_argument('--repeats',type=int,default=5)
    args=p.parse_args()
    if not 1000<=args.rows<=2000000 or not 1<=args.repeats<=9: p.error('rows 1000–2000000; repeats 1–9')
    with tempfile.TemporaryDirectory(prefix='orbit-paired-') as tmp:
        os.environ['APPDATA']=os.environ['LOCALAPPDATA']=tmp
        from orbit.core import intelligence as new, storage
        from orbit.core.db import connection
        from orbit.collectors import sources, details, live, system_preview
        spec=importlib.util.spec_from_file_location('intelligence_old',args.baseline/'orbit/core/intelligence.py')
        old=importlib.util.module_from_spec(spec); sys.modules[spec.name]=old; spec.loader.exec_module(old)
        db=Path(tmp)/'synth.db'; storage.migrate_db(db); anchor=datetime(2026,12,10,12).timestamp()
        cases=[(live.SOURCE,live.APP,r'C:\Synthetic\fixture.exe','fixture'),(details.CHROME,details.CAT_WEB,'https://example.test/fixture','fixture'),(details.STEAM,details.CAT_GAME,'','jeu'),(details.SYSTEM,details.CAT_SYSTEM,'',next(iter(system_preview.LABELS.values()))),('other','other','','unknown')]
        try:
            with connection(db) as c:
                c.executemany('INSERT INTO events(shortcut_path,event_time,source,category,target_path,display_name) VALUES(?,?,?,?,?,?)',((str(i),anchor-i%1209600,*cases[i%len(cases)]) for i in range(args.rows)))
            samples={'BIS6':[],'BIS7':[]}; graphs={'BIS6':[],'BIS7':[]}
            for i in range(args.repeats):
                for graph in (False,True):
                    results=[]
                    for label,mod in ((('BIS6',old),('BIS7',new)) if i%2==0 else (('BIS7',new),('BIS6',old))):
                        start=time.perf_counter(); result=mod.investigate(db,mod.parse('tout 7 jours',date(2026,12,10)),graph=graph)
                        (graphs if graph else samples)[label].append(time.perf_counter()-start)
                        results.append({k:result[k] for k in ('current','previous')})
                    if results[0]!=results[1]: raise AssertionError('Rapports différents')
            with connection(db,readonly=True) as c:
                if c.execute('PRAGMA quick_check').fetchall()!=[('ok',)]: raise AssertionError('Intégrité SQLite')
            print(json.dumps({'rows':args.rows,'runs_per_mode_per_version':args.repeats,'sample_limit':new.MAX_ROWS,'exact_report_equality':True,'integrity':'ok','aggregate_seconds':samples,'graph_seconds':graphs,'aggregate_median_s':{k:statistics.median(v) for k,v in samples.items()},'graph_median_s':{k:statistics.median(v) for k,v in graphs.items()}},indent=2))
        finally:
            for handler in list(sources.logger.handlers): sources.logger.removeHandler(handler); handler.close()
if __name__=='__main__': main()
