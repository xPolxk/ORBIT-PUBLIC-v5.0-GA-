"""Optional integration qualification using a real Chrome/Chromium, never a personal profile.
Requires playwright only for this probe; no browser downloads or runtime dependency.
Browser traffic for the synthetic pages is intercepted locally. Browser policies remain in force.
"""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import shutil
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
URLS = (
    'https://orbit-fixture.test/alpha?q=alpha&token=synthetic-secret',
    'https://orbit-fixture.test/beta?q=beta',
    'https://excluded.orbit-fixture.test/private?token=synthetic-secret',
)
ALLOWED = 'https://orbit-fixture.test'
EXCLUDED = ('excluded.orbit-fixture.test',)


def verify_history(source, db, *, require_browser_titles=False):
    """Closed browser history, compared to the exact dates in its SQLite DB."""
    from orbit.collectors import details
    from orbit.core import storage, chrome_sync
    from orbit.core.privacy import Rules
    from orbit.core.db import connection
    if not source.is_file():
        raise ValueError('Browser history absent')
    # A closed Chromium may retain a zero-header rollback journal or a WAL.
    # Reference reads use a separate copy, never a SQLite handle on Chrome.
    state=details._snapshot_state(source)
    def signatures():
        paths=[source,*[Path(str(source)+s) for s in ('-wal','-shm','-journal') if Path(str(source)+s).exists()]]
        return {p.name:details._file_digest(p).hex() for p in paths}
    before=signatures()
    with tempfile.TemporaryDirectory(prefix='orbit-chrome-reference-') as reference:
        copy=Path(reference)/'History'
        shutil.copyfile(source,copy)
        wal=Path(str(source)+'-wal')
        if wal.exists(): shutil.copyfile(wal,Path(str(copy)+'-wal'))
        if signatures()!=before or details._snapshot_state(source)!=state:
            raise ValueError('Browser fixture changed during reference copy')
        with closing(sqlite3.connect(copy)) as con:
            visits=con.execute('SELECT u.url,v.visit_time FROM visits v JOIN urls u ON u.id=v.url WHERE (v.transition & 255) NOT IN (3,4)').fetchall()
            titles=dict(con.execute('SELECT url,title FROM urls')) if any(r[1]=='title' for r in con.execute('PRAGMA table_info(urls)')) else {}
    if not set(URLS) <= {url for url, _ in visits}:
        raise ValueError('Expected browser visits absent')
    # The disposable profile may contain browser-internal URLs; require all actual
    # HTTP(S) visits to belong to the controlled fixture before importing it.
    if any(url.startswith(('https://','http://')) and url not in URLS for url,_ in visits):
        raise ValueError('Unexpected HTTP(S) visit in disposable profile')
    if require_browser_titles and any(titles.get(url) != 'ORBIT fixture' for url in URLS):
        raise ValueError('Browser titles absent or incorrect')
    expected = sorted((stamp-details.EPOCH_US)/1_000_000 for url,stamp in visits if url in URLS[:2])
    storage.migrate_db(db)
    cache = details.ChromeCache()
    first = details.chrome_sync_import(db,source,Rules(),domains=EXCLUDED,cache=cache)
    second = details.chrome_sync_import(db,source,Rules(),domains=EXCLUDED,cache=cache)
    with connection(db,readonly=True) as con:
        rows = con.execute('SELECT target_path,event_time,display_name FROM events WHERE source=? ORDER BY event_time',(details.CHROME,)).fetchall()
        integrity = con.execute('PRAGMA quick_check').fetchall()==[('ok',)]
    if first.inserted != len(expected) or second.inserted != 0 or len(rows)!=len(expected):
        raise ValueError('Import count or deduplication mismatch')
    # _INSERT_SQL uses display_name for the hostname, not a raw URL.
    if any(row[0]!=ALLOWED or row[2]!='orbit-fixture.test' for row in rows) or [row[1] for row in rows]!=expected:
        raise ValueError('Domain minimization, exclusion or timestamp mismatch')
    # Independent temporary DB per consent mode: do not enrich or overwrite earlier rows.
    with tempfile.TemporaryDirectory(prefix='orbit-chrome-precision-') as precision_root:
        for mode in (chrome_sync.PATH,chrome_sync.FULL):
            target=Path(precision_root)/(mode+'.db'); storage.migrate_db(target)
            cache=details.ChromeCache()
            result=details.chrome_sync_import(target,source,Rules(),domains=EXCLUDED,cache=cache,precision=mode)
            repeat=details.chrome_sync_import(target,source,Rules(),domains=EXCLUDED,cache=cache,precision=mode)
            with connection(target,readonly=True) as con:
                observed=sorted(con.execute('SELECT target_path,event_time,display_name FROM events WHERE source=?',(details.CHROME,)))
                if con.execute('PRAGMA quick_check').fetchall()!=[('ok',)]: raise ValueError('Detailed DB integrity failed')
            # Independent reference for our fixed, simple ASCII fixture URLs.
            # Never call the collector's URL/title transformation to build its oracle.
            expected_full={URLS[0]:ALLOWED+'/alpha?q=alpha', URLS[1]:ALLOWED+'/beta?q=beta'}
            expected_rows=sorted((url.split('?',1)[0] if mode == chrome_sync.PATH else expected_full[url],
                (stamp-11644473600000000)/1_000_000,
                'orbit-fixture.test' if url==URLS[0] else titles.get(url) or 'orbit-fixture.test') for url,stamp in visits if url in URLS[:2])
            if observed!=expected_rows or result.inserted!=len(expected_rows) or repeat.inserted!=0:
                raise ValueError('Detailed consent mode mismatch')
    if not integrity or signatures()!=before or details._snapshot_state(source)!=state:
        raise ValueError('Source changed or target integrity failed')
    return {'visits_fixture':sum(url in URLS for url,_ in visits),'inserted':first.inserted,'repeat_inserted':second.inserted,
            'excluded_visits':sum(url==URLS[2] for url,_ in visits),'exact_timestamps':True,'domain_only':True,'path_mode':True,'full_mode':True,'titles_checked':bool(titles),'source_unchanged':True,'sqlite_integrity':True}


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--browser',type=Path,help='Trusted installed Chrome/Chromium executable'); p.add_argument('--report',type=Path,required=True); args=p.parse_args()
    from scripts.odk_core.report import atomic_json, source_hash, harness_hash
    report={'status':'ECHEC','stage':'launch','source_sha256':source_hash(ROOT),'test_suite_sha256':harness_hash(ROOT),'personal_profile_accessed':False,'browser':'installed_chrome_or_chromium','elapsed_s':0}
    start=time.monotonic()
    try:
        from playwright.sync_api import sync_playwright
        with tempfile.TemporaryDirectory(prefix='orbit-browser-fixture-') as tmp:
            base=Path(tmp); profile=base/'browser'; profile.mkdir(); data=base/'data'; data.mkdir()
            # Set the application paths BEFORE importing application modules.
            os.environ['APPDATA']=os.environ['LOCALAPPDATA']=str(data)
            with sync_playwright() as pw:
                options={'headless':True,'chromium_sandbox':True,'timeout':15000,'args':['--disable-background-networking','--no-first-run','--no-default-browser-check']}
                if args.browser: options['executable_path']=str(args.browser.resolve())
                else: options['channel']='chrome'
                # No explicit sandbox disabling or policy changes on user machines.
                ctx=pw.chromium.launch_persistent_context(str(profile),**options)
                try:
                    report['stage']='navigation'
                    ctx.route('**/*',lambda route: route.fulfill(status=200,content_type='text/html',body='<html><title>ORBIT fixture</title><body>Fixture</body></html>') if route.request.url in URLS else route.abort())
                    page=ctx.pages[0] if ctx.pages else ctx.new_page()
                    for url in URLS:
                        page.goto(url,wait_until='load',timeout=10000)
                        if page.title()!='ORBIT fixture': raise ValueError('Fixture navigation not confirmed')
                    # Wait for the history backend to commit before closing normally.
                    page.wait_for_timeout(1500)
                finally: ctx.close()
            report['stage']='import'
            try:
                report.update(verify_history(profile/'Default'/'History',base/'orbit.db',require_browser_titles=True))
            finally:
                sources=sys.modules.get('orbit.collectors.sources')
                if sources is not None:
                    for handler in list(sources.logger.handlers): sources.logger.removeHandler(handler); handler.close()
        report.update(status='OK',stage='complete')
    except Exception as exc:
        # Never publish local paths, browser logs, or exception messages.
        text=str(exc)
        report['reason']='BROWSER_POLICY_BLOCKED' if 'ERR_BLOCKED_BY_ADMINISTRATOR' in text else 'TIMEOUT' if 'Timeout' in type(exc).__name__ else type(exc).__name__
    finally:
        report['elapsed_s']=round(time.monotonic()-start,3); atomic_json(args.report.resolve(),report)
    print(report['status'],report['stage'],report.get('reason',''))
    return 0 if report['status']=='OK' else 1


if __name__=='__main__':
    if str(ROOT) not in sys.path: sys.path.insert(0,str(ROOT))
    sys.exit(main())
