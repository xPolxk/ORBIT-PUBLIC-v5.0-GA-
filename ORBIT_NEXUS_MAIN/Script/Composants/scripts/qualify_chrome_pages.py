"""Synthetic Chrome with 50,003 visits: no real browser/profile is accessed."""
import hashlib, os, sys, tempfile, time
from pathlib import Path

def run():
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    with tempfile.TemporaryDirectory(prefix='orbit-chrome-qualification-') as tmp:
        root=Path(tmp)
        os.environ['APPDATA']=os.environ['LOCALAPPDATA']=str(root)
        from orbit.collectors import details, sources
        from orbit.core import storage
        from orbit.core.db import connection
        from orbit.core.privacy import Rules
        from scripts.validate_copy import snapshot
        try:
            storage.ensure_db(); db=storage.DB_PATH; source=root/'History'; stamp=1700000000
            with connection(source) as con:
                con.execute('CREATE TABLE urls(id INTEGER PRIMARY KEY,url TEXT)')
                con.execute('CREATE TABLE visits(id INTEGER PRIMARY KEY,url INTEGER,visit_time INTEGER,transition INTEGER)')
                con.execute("INSERT INTO urls VALUES(1,'https://synthetic.test/example?token=fake')")
                con.executemany('INSERT INTO visits VALUES(?,1,?,0)',((i,details.EPOCH_US+stamp*1_000_000) for i in range(1,50_004)))
            before=hashlib.sha256(source.read_bytes()).digest()
            start=time.monotonic()
            first=details.chrome_sync_import(db,source,Rules(),now=stamp+1,cache=details.ChromeCache())
            elapsed1=time.monotonic()-start
            start=time.monotonic()
            second=details.chrome_sync_import(db,source,Rules(),now=stamp+1,cache=details.ChromeCache())
            elapsed2=time.monotonic()-start
            assert first.inserted==50_000 and first.limited and second.inserted==3 and not second.limited
            with connection(db,readonly=True) as con:
                assert con.execute('SELECT COUNT(*) FROM events').fetchone()==(50_003,)
                assert con.execute('SELECT DISTINCT target_path FROM events').fetchall()==[('https://synthetic.test',)]
                assert con.execute('SELECT COUNT(*) FROM orbit_chrome_progress').fetchone()==(0,)
                assert con.execute('PRAGMA quick_check').fetchall()==[('ok',)]
            assert hashlib.sha256(source.read_bytes()).digest()==before
            state=snapshot(db); backup=storage.backup_to(root/'backup.db'); assert snapshot(backup)==state
            print(f'Visites synthétiques : 50003 ; première page : {first.inserted} en {elapsed1:.3f} s ; reprise : {second.inserted} en {elapsed2:.3f} s.')
            print('Source inchangée, domaines seuls, pas de doublon, repère clôturé, SQLite et sauvegarde OK.')
        finally:
            for handler in list(sources.logger.handlers): sources.logger.removeHandler(handler); handler.close()
if __name__=='__main__': run()
