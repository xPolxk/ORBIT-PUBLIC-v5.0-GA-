"""24h virtuelles, exclusivement données synthétiques ; pas un test CPU/Qt/Win32."""
import argparse
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]

def simulate(root, seconds):
    from orbit.core import analytics, storage
    from orbit.core.db import connection
    from orbit.core.controller import Collector,Command
    from orbit.core.usage import Usage,IntervalBuffer
    from orbit.collectors import sources,live
    db=root/'activity.db'; previous=storage.DB_PATH; storage.DB_PATH=db
    try:
        storage.ensure_db()
        clock=[0]; base=1700000000; obs=[None]; expected=0; last=None
        # All timestamps and HWND/PID pairs are synthetic, no real Win32 API calls.
        class SyntheticUsage(Usage):
            def sample(self,observation,now=None,wall=None):
                super().sample(observation,clock[0],base+clock[0])
        class SyntheticSession(live.Session):
            def poll(self,db,observation):
                return super().poll(db,observation,is_present=lambda _:None,stamp=base+clock[0])
        usage=SyntheticUsage(IntervalBuffer(lambda:db,analytics.record_intervals,clock=lambda:clock[0]))
        c=Collector(db_path=lambda:db,foreground_fn=lambda **_:obs[0],session_factory=SyntheticSession,usage=usage,
                    scan_fn=lambda *_:0,full_scan_fn=lambda *_:0,clock=lambda:clock[0],logger=sources.logger)
        c.handle(Command.START)
        start=time.monotonic(); max_pending=0; max_seen=0
        for i in range(seconds):
            clock[0]=i
            # 30s of unknown observation each hour; switch every 5min.
            obs[0]=None if i%3600<30 else live.Observation(i//300%3+1,i//300%3+10,'demo'+str(i//300%3)+'.exe')
            app=obs[0].executable if obs[0] else None
            if app and app==last: expected+=1
            last=app
            result=c.tick()
            if result.stopped or c.error: raise RuntimeError('Erreur du contrôleur simulé.')
            max_pending=max(max_pending,len(usage.sink.pending)); max_seen=max(max_seen,len(c.session.seen))
        c.handle(Command.STOP); usage.flush()
        with connection(db) as con:
            integrity=con.execute('PRAGMA quick_check').fetchall()==[('ok',)]
            duration=con.execute('SELECT coalesce(sum(end-start),0) FROM usage_spans').fetchone()[0]
            traces=con.execute('SELECT count(*) FROM events').fetchone()[0]
            spans=con.execute('SELECT count(*) FROM usage_spans').fetchone()[0]
        if not integrity or duration!=expected or max_pending>15 or max_seen>128: raise AssertionError('Invariant du test d’endurance violé.')
        return {'seconds':seconds,'expected':expected,'duration':duration,'traces':traces,'spans':spans,'max_pending':max_pending,'max_seen':max_seen,'integrity':integrity,'runtime':time.monotonic()-start}
    finally: storage.DB_PATH=previous

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--seconds',type=int,default=86400); args=p.parse_args()
    if not 1<=args.seconds<=86400: p.error('1 à 86400 secondes simulées')
    sys.path.insert(0,str(ROOT))
    with tempfile.TemporaryDirectory(prefix='orbit-soak-') as tmp:
        root=Path(tmp)
        for name in ('LOCALAPPDATA','APPDATA'):
            loc=root/name; loc.mkdir(); os.environ[name]=str(loc)
        try:
            report=simulate(root,args.seconds)
            for key,value in report.items(): print(f'{key}: {value}')
        finally:
            # Close our own isolated logger before deleting its directory on Windows.
            import logging
            logger=logging.getLogger('WindowsActivityExplorer.sources')
            for handler in list(logger.handlers):
                logger.removeHandler(handler); handler.close()
