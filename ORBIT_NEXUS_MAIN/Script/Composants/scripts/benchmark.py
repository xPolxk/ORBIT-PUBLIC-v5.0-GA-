"""Synthetic, isolated load test. No actual user records are used."""
import argparse
import os
import sys
import tempfile
import shutil
import time
from pathlib import Path


def main():
    parser=argparse.ArgumentParser(description='Mesurer ORBIT sur une base synthétique temporaire')
    parser.add_argument('--rows',type=int,default=1_000_000)
    args=parser.parse_args()
    if not 1<=args.rows<=10_000_000: parser.error('1 à 10 000 000 lignes')
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    with tempfile.TemporaryDirectory(prefix='orbit-benchmark-') as tmp:
        root=Path(tmp)
        # Conservative preflight for DB, temporary SQLite files and full CSV.
        if shutil.disk_usage(root).free < args.rows*1024+128*1024**2:
            parser.error('Espace libre insuffisant pour la charge synthétique demandée.')
        os.environ['LOCALAPPDATA']=str(root); os.environ['APPDATA']=str(root)
        from orbit.core import storage,history
        from orbit.core.db import connection
        from orbit.collectors import sources
        import platform,sqlite3
        storage.ensure_db(); db=storage.DB_PATH; now=time.time()
        print(f'{platform.system()} | Python {sys.version.split()[0]} | SQLite {sqlite3.sqlite_version} | {args.rows} lignes synthétiques',flush=True)
        def measure(label,action):
            start=time.perf_counter(); value=action(); print(f'{label} : {time.perf_counter()-start:.3f} s',flush=True); return value
        def fill():
            with connection(db) as con:
                con.executemany(sources._INSERT_SQL,((f'fake:{i}',f'C:\\Synthetic\\File-{i%10000}.txt',f'File-{i%10000}.txt',now-i*3,'Synthétique','Moyenne','Fichier référencé','Donnée fictive pour benchmark, aucune activité réelle.') for i in range(args.rows)))
        measure('Insertion',fill)
        print(f'Taille SQLite : {db.stat().st_size/1024**2:.2f} Mio',flush=True)
        recent=measure('Page récente et compteurs',lambda:history.query_page(db,history.Filters(scope=history.SCOPE_RECENT),now=now))
        if recent[1]!=min(args.rows,2400) or recent[3]!=args.rows: raise AssertionError('Compte récent ou total incorrect.')
        measure('Page profonde',lambda:history.query_page(db,history.Filters(),page=max(0,args.rows//200-2)))
        search=measure('Recherche littérale',lambda:history.query_page(db,history.Filters(term='File-9999')))
        if search[1]!=args.rows//10000: raise AssertionError('Compte de recherche incorrect.')
        exported=measure('Export CSV complet',lambda:history.export_filtered(db,root/'synthetic.csv',history.Filters()))
        if exported!=args.rows: raise AssertionError('Export incomplet.')
        with connection(db) as con:
            integrity=con.execute('PRAGMA quick_check').fetchall()
            print('Intégrité :',integrity,flush=True)
            if integrity!=[('ok',)]: raise AssertionError('Intégrité SQLite incorrecte.')
            print('Plan récent :',con.execute('EXPLAIN QUERY PLAN SELECT * FROM events WHERE event_time>? AND manual_archived=0 ORDER BY event_time DESC,id DESC LIMIT 200',(now-7200,)).fetchall(),flush=True)
        for handler in list(sources.logger.handlers):
            sources.logger.removeHandler(handler); handler.close()
    return 0


if __name__=='__main__': sys.exit(main())
