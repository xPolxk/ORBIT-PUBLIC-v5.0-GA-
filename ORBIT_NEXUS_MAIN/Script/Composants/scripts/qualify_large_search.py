"""Paired synthetic search benchmark; baseline is trusted local beta4 source.
No real profiles or history. Use --rows 1000000 (or 10000000), --repeats 3.
"""
import argparse
import importlib.util
import os
import shutil
import sqlite3
import statistics
import sys
import tempfile
import time
from datetime import date
from pathlib import Path
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--baseline',type=Path,required=True,help='Trusted baseline project directory')
    p.add_argument('--rows',type=int,default=1000000)
    p.add_argument('--repeats',type=int,default=3)
    p.add_argument('--only',choices=('all','deep','rare'),default='all')
    p.add_argument('--unique',action='store_true',help='Unique text per row to expose memo overhead')
    args=p.parse_args()
    if not 10000<=args.rows<=10000000 or not 1<=args.repeats<=9: p.error('rows: 10000–10000000; repeats: 1–9')
    sys.path.insert(0,str(ROOT))
    with tempfile.TemporaryDirectory(prefix='orbit-large-search-') as tmp:
        root=Path(tmp)
        if shutil.disk_usage(root).free < args.rows*1024+128*1024**2: p.error('Espace libre insuffisant')
        os.environ['APPDATA']=os.environ['LOCALAPPDATA']=str(root)
        from orbit.core import history,storage
        from orbit.core.db import connection
        from orbit.collectors import sources
        spec=importlib.util.spec_from_file_location('legacy_history',args.baseline/'orbit/core/history.py')
        old=importlib.util.module_from_spec(spec); sys.modules[spec.name]=old; spec.loader.exec_module(old)
        db=root/'synthetic.db'; now=1796626800; today=date(2026,12,7)
        with patch.object(storage,'DB_PATH',db): storage.ensure_db()
        start=time.perf_counter()
        with connection(db) as c:
            # Repeated timestamps, out-of-order inserts; some unknown dates.
            c.executemany(sources._INSERT_SQL,((f'fake:{i}',f'C:\\Synthetic\\File-{(i if args.unique else i%10000)}.txt',f'File-{(i if args.unique else i%10000)}.txt',0 if i%101==0 else now-((i*7919)%args.rows)//3*3,'Synthétique','Moyenne','Fichier référencé','Donnée fictive pour benchmark, aucune activité réelle.') for i in range(args.rows)))
            c.execute('UPDATE events SET manual_archived=1 WHERE id%11=0')
        print(f'Python {sys.version.split()[0]} | SQLite {sqlite3.sqlite_version} | {args.rows} lignes | insertion {time.perf_counter()-start:.3f}s | {db.stat().st_size/1024**2:.2f} Mio',flush=True)
        cases=[('last',{},10**9),('deep_archive',{'scope':'archive'},10**9),('rare',{'term':'File-9999'},0),('absent',{'term':'introuvable'},0),('common_first',{'term':'File'},0),('common_last',{'term':'File'},10**9)]
        if args.only=='deep': cases=cases[:2]
        if args.only=='rare': cases=cases[2:4]
        for label,kwargs,page in cases:
            times=[[],[]]; expected=None
            for i in range(args.repeats):
                for j in ((0,1) if i%2==0 else (1,0)):
                    module=(old,history)[j]; start=time.perf_counter()
                    result=module.query_page(db,module.Filters(**kwargs),page,today=today,now=now,include_ids=True)
                    times[j].append(time.perf_counter()-start)
                    if expected is None: expected=result
                    if result!=expected: raise AssertionError(f'Résultats différents : {label}')
            a,b=map(statistics.median,times)
            print(f'{label}: référence {a:.4f}s -> courant {b:.4f}s ({(1-b/a)*100:+.1f}% réduction); compte={expected[1]} page={expected[2]} égalité exacte; essais={times}',flush=True)
        with connection(db,readonly=True) as c:
            integrity=c.execute('PRAGMA quick_check').fetchall()
            if integrity!=[('ok',)]: raise AssertionError(integrity)
            print('Intégrité SQLite : OK',flush=True)
        for handler in list(sources.logger.handlers): sources.logger.removeHandler(handler); handler.close()
    return 0

if __name__=='__main__': raise SystemExit(main())
