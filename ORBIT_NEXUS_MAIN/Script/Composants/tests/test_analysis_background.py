"""Read-only analytics, snapshot consistency, and transactional batching."""
import random
import sqlite3
import tempfile
import threading
import time
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from contextlib import contextmanager
from orbit.core import analytics, storage, history
from orbit.core.db import connection
from orbit.core.history_reader import LatestReader, Outcome


class AnalysisTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.db=Path(tmp.name)/'activity.db'
        self.day=date(2026,12,7); self.start,self.end=analytics.day_bounds(self.day)
        with patch.object(storage,'DB_PATH',self.db): storage.ensure_db()
        with connection(self.db) as con:
            con.executemany('INSERT INTO events(shortcut_path,event_time,source,category) VALUES(?,?,?,?)',
                [(str(i),stamp,'synthetic',cat) for i,(stamp,cat) in enumerate([(0,'unknown'),(self.start,'A'),(self.start+3600,'B'),(self.start+3601,'B'),(self.end,'C'),(self.start-1,'A')])])
        analytics.record_intervals(self.db,[('s','app.exe',self.start,self.start+1),('s','app.exe',self.start+1,self.start+2)])

    def test_stats_equivalence_and_readonly(self):
        for period in ('Jour','7 jours','30 jours','365 jours'):
            with self.subTest(period=period):
                before=self.db.read_bytes()
                r=analytics.query_view(analytics.ViewRequest(self.db,'stats',self.day,period))
                self.assertEqual(r['summary'],analytics.summary(self.db,*analytics.period_bounds(self.day,period)))
                self.assertEqual(r['previous'],analytics.previous_period(self.db,self.day,period))
                self.assertEqual(r['hours'],analytics.hour_counts(self.db,self.day))
                self.assertEqual(self.db.read_bytes(),before)

    def test_timeline_equivalence(self):
        for quarter in range(5):
            r=analytics.query_view(analytics.ViewRequest(self.db,'timeline',self.day,quarter=quarter))
            self.assertEqual(r['timeline'],analytics.day_timeline(self.db,self.day,quarter=quarter))

    def test_calendar_displayed_month_independent_of_day(self):
        req=analytics.ViewRequest(self.db,'calendar',self.day,month=(2026,11))
        self.assertEqual(analytics.query_view(req)['calendar'],{})
        req=analytics.ViewRequest(self.db,'calendar',self.day,month=(2026,12))
        r=analytics.query_view(req)
        self.assertEqual(r['calendar'][self.day.isoformat()],3)
        self.assertEqual(sum(r['hours']),3)

    def test_missing_and_invalid_never_create(self):
        missing=self.db.parent/'missing.db'
        with self.assertRaises(sqlite3.OperationalError): analytics.query_view(analytics.ViewRequest(missing,'stats',self.day))
        self.assertFalse(missing.exists())
        with self.assertRaises(ValueError): analytics.query_view(analytics.ViewRequest(self.db,'invalid',self.day))

    def test_cancellation_before_and_during_sql(self):
        req=analytics.ViewRequest(self.db,'stats',self.day)
        with patch.object(analytics,'connection') as con:
            with self.assertRaises(history.QueryCancelled): analytics.query_view(req,lambda:True)
            con.assert_not_called()
        with connection(self.db) as con:
            con.executemany('INSERT INTO events(shortcut_path,event_time,source) VALUES(?,?,?)',((f'row{i}',self.start+i%3600,'synthetic') for i in range(5000)))
        calls=0
        def cancelled():
            nonlocal calls; calls+=1; return calls>=5
        with self.assertRaises(history.QueryCancelled): analytics.query_view(req,cancelled)
        self.assertGreaterEqual(calls,5)
        with connection(self.db) as con:
            con.execute('INSERT INTO events(shortcut_path,event_time,source) VALUES(?,?,?)',('after',1,'x'))

    def test_all_metrics_same_snapshot_even_if_writer_commits(self):
        # WAL used only on this private synthetic database.
        with connection(self.db) as con: con.execute('PRAGMA journal_mode=WAL')
        original=analytics._summary; invoked=False
        def after_read(con,start,end,**kwargs):
            nonlocal invoked
            r=original(con,start,end,**kwargs)
            if not invoked:
                invoked=True
                with connection(self.db) as writer:
                    writer.execute('INSERT INTO events(shortcut_path,event_time,source) VALUES(?,?,?)',('new',self.start+3,'x'))
            return r
        with patch.object(analytics,'_summary',side_effect=after_read):
            r=analytics.query_view(analytics.ViewRequest(self.db,'stats',self.day))
        self.assertEqual(r['summary']['traces'],3)
        self.assertEqual(sum(r['hours']),3)
        self.assertEqual(sum(analytics.hour_counts(self.db,self.day)),4)

    def test_batch_same_rows_as_unbatched_with_multiple_sessions(self):
        other=self.db.parent/'compare.db'
        with patch.object(storage,'DB_PATH',other): storage.ensure_db()
        rng=random.Random(274)
        stamps={'s':self.start+2,'t':self.start,'u':self.start}
        rows=[('s','app.exe',self.start,self.start+1),('s','app.exe',self.start+1,self.start+2)]
        analytics.record_intervals(other,rows)
        rows=[]
        for _ in range(350):
            session=rng.choice(tuple(stamps)); start=stamps[session]+rng.choice((0,0,1)); end=start+1
            stamps[session]=end; rows.append((session,rng.choice(('app.exe','app.exe','other.exe')),start,end))
        analytics.record_intervals(self.db,rows)
        for row in rows: analytics.record_intervals(other,[row])
        def contents(db):
            with connection(db,readonly=True) as con: return con.execute('SELECT * FROM usage_spans ORDER BY id').fetchall()
        self.assertEqual(contents(self.db),contents(other))

    def test_contiguous_batch_minimizes_statements(self):
        trace=[]
        @contextmanager
        def counted(*a,**kw):
            with connection(*a,**kw) as con:
                con.set_trace_callback(trace.append); yield con
        with patch.object(analytics,'connection',counted):
            analytics.record_intervals(self.db,[('s','app.exe',self.start+i,self.start+i+1) for i in range(2,17)])
        self.assertEqual(sum(s.startswith('SELECT id') for s in trace),1)
        self.assertEqual(sum(s.startswith('UPDATE usage_spans') for s in trace),1)
        self.assertEqual(analytics.summary(self.db,self.start,self.end)['seconds'],17)

    def test_deferred_update_rolls_back_if_insert_fails(self):
        with connection(self.db) as con:
            con.execute("CREATE TRIGGER reject_bad BEFORE INSERT ON usage_spans WHEN NEW.app='bad' BEGIN SELECT RAISE(ABORT,'synthetic'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            analytics.record_intervals(self.db,[('s','app.exe',self.start+2,self.start+3),('s','bad',self.start+3,self.start+4)])
        self.assertEqual(analytics.summary(self.db,self.start,self.end)['seconds'],2)


class BridgeTests(unittest.TestCase):
    def test_actual_thread_latest_request_only(self):
        entered=threading.Event(); release=threading.Event(); calls=[]
        def read(req,cancelled):
            calls.append(req)
            if req=='old': entered.set(); release.wait(2); self.assertTrue(cancelled())
            return req
        reader=LatestReader(read)
        try:
            reader.request('old'); self.assertTrue(entered.wait(1)); reader.request('middle'); reader.request('new'); release.set()
            end=time.monotonic()+3; outcome=None
            while outcome is None and time.monotonic()<end:
                outcome=reader.poll(); time.sleep(.005)
            self.assertEqual(outcome.value,'new'); self.assertEqual(calls,['old','new'])
        finally:
            release.set(); reader.close()

    def test_ui_rejects_stale_request_database_view_and_modal(self):
        from tests import qt_stubs
        from orbit.ui import main
        req=analytics.ViewRequest(Path('db'),'stats',date(2026,12,7))
        page=SimpleNamespace(current_request=Mock(return_value=req),present_analysis=Mock(),analysis_failed=Mock())
        w=SimpleNamespace(_analytics_reader=Mock(poll=Mock(return_value=Outcome(req,'result'))),_quitting=False,_modal_barrier=True,current_view='stats',analytics_pages={'stats':page})
        with patch.object(main.QApplication,'activeModalWidget',return_value=None),patch.object(main.QApplication,'activePopupWidget',return_value=None),patch.object(storage,'DB_PATH',req.db):
            main.MainWindow.process_analytics_reader(w); w._analytics_reader.poll.assert_not_called()
            w._modal_barrier=False; w.current_view='history'; main.MainWindow.process_analytics_reader(w)
            w.current_view='stats'; page.current_request.return_value=analytics.ViewRequest(req.db,'stats',date(2026,12,6)); main.MainWindow.process_analytics_reader(w)
            page.current_request.return_value=req
            with patch.object(storage,'DB_PATH',Path('other')): main.MainWindow.process_analytics_reader(w)
            page.present_analysis.assert_not_called()
            main.MainWindow.process_analytics_reader(w); page.present_analysis.assert_called_once_with('result')
            w._analytics_reader.poll.return_value=Outcome(req,error=OSError('synthetic'))
            main.MainWindow.process_analytics_reader(w); page.analysis_failed.assert_called_once()

    def test_inactive_page_does_not_submit(self):
        from tests import qt_stubs
        from orbit.ui import main
        req=analytics.ViewRequest(Path('db'),'stats',date(2026,12,7))
        w=SimpleNamespace(_analytics_reader=Mock(request=Mock(return_value=True)),_quitting=False,_modal_barrier=False,current_view='history')
        self.assertFalse(main.MainWindow.request_analysis(w,req)); w._analytics_reader.request.assert_not_called()
        w.current_view='stats'; self.assertTrue(main.MainWindow.request_analysis(w,req)); w._analytics_reader.request.assert_called_once_with(req)

class WorkerRetentionTests(unittest.TestCase):
    def test_idle_worker_does_not_keep_last_result_or_job(self):
        import weakref
        from orbit.core.worker import SerialWorker
        from tests.test_worker import wait
        class Payload: pass
        worker=SerialWorker()
        try:
            payload=Payload(); ref=weakref.ref(payload)
            job=lambda p=payload:p
            worker.submit('synthetic',job); del job,payload
            outcome=wait(worker); self.assertIsNotNone(ref()); del outcome
            deadline=time.monotonic()+1
            while ref() is not None and time.monotonic()<deadline: time.sleep(.005)
            self.assertIsNone(ref())
        finally: worker.close()

class UsageMemoryTests(unittest.TestCase):
    def test_persistent_sink_without_redundant_in_memory_totals(self):
        from orbit.core.usage import Usage
        sink=Mock(); usage=Usage(sink=sink,track_totals=False)
        for i in range(1000):
            o=SimpleNamespace(executable=f'fake{i}.exe',pid=i,created=i+1)
            usage.sample(o,2*i,1700000000+2*i)
            usage.sample(o,2*i+1,1700000001+2*i)
        self.assertEqual(usage.ranked(),[])
        self.assertEqual(sink.call_count,1000)
        self.assertEqual(sink.call_args.args[1],'fake999.exe')
