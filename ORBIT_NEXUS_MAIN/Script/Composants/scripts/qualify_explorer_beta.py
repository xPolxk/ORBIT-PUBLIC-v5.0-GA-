"""Synthetic EXPLORER archive/day benchmark; no personal history access."""
import argparse
import os
import sys
import tempfile
import time
from datetime import date, datetime
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]

def run(root, rows):
    from orbit.core import storage, explorer_workspace as w
    from orbit.core.db import connection
    from orbit.collectors import sources, live
    db=root/'activity.db'; archive=root/'archive.db'; day=date(2026,1,1); t=datetime(2026,1,1).timestamp()
    storage.migrate_db(db)
    start=time.monotonic()
    with connection(db) as con:
        con.executemany('INSERT INTO events(shortcut_path,event_time,source,category) VALUES(?,?,?,?)',
            ((str(i),0 if i%10==0 else t+i%86400,live.SOURCE,live.APP) for i in range(rows)))
        con.executemany('INSERT INTO usage_spans(session,app,start,end) VALUES(?,?,?,?)', [('a','app.exe',t,t+60),('b','app.exe',t+30,t+90),('c','other.exe',t+80,t+100)])
    insertion=time.monotonic()-start
    start=time.monotonic(); report=w.day_report(db,day); day_time=time.monotonic()-start
    unknown=(rows+9)//10
    assert report['records']==rows-unknown and report['unknown_dates_global']==unknown and report['measured_seconds']==100 and report['ambiguous_seconds']==10
    start=time.monotonic(); count,spans=w.create_snapshot(db,archive); archive_time=time.monotonic()-start
    assert (count,spans)==(rows,3)
    # Compare ALL inherited rows in both directions, including columns not used by the projection.
    start=time.monotonic()
    with connection(archive,readonly=True) as con:
        con.execute('ATTACH DATABASE ? AS original',(db.as_uri()+'?mode=ro',))
        for table in ('events','usage_spans'):
            for left,right in (('main','original'),('original','main')):
                assert con.execute(f'SELECT 1 FROM (SELECT * FROM {left}.{table} EXCEPT SELECT * FROM {right}.{table}) LIMIT 1').fetchone() is None
        assert con.execute('PRAGMA main.quick_check').fetchall()==[('ok',)]
    verify_time=time.monotonic()-start
    return {'rows':rows,'unknown':unknown,'dated':report['records'],'measured_seconds':100,'ambiguous_seconds':10,
        'insertion_s':round(insertion,3),'day_report_s':round(day_time,3),'archive_s':round(archive_time,3),'all_rows_compare_s':round(verify_time,3), 'archive_bytes':archive.stat().st_size,'integrity':'OK','all_inherited_rows_equal':True}

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--rows',type=int,default=1000000); args=p.parse_args()
    if not 1<=args.rows<=1000000: p.error('1 à 1 000 000 lignes')
    sys.path.insert(0,str(ROOT))
    with tempfile.TemporaryDirectory(prefix='orbit-explorer-qualify-') as tmp:
        root=Path(tmp)
        for name in ('LOCALAPPDATA','APPDATA'):
            path=root/name; path.mkdir(); os.environ[name]=str(path)
        try:
            import json
            print(json.dumps(run(root,args.rows),indent=2))
        finally:
            import logging
            logger=logging.getLogger('WindowsActivityExplorer.sources')
            for handler in list(logger.handlers):
                logger.removeHandler(handler); handler.close()
