"""Smoke check for the packaged program, on an isolated temporary database."""
import os
import logging
from contextlib import contextmanager
import tempfile
import time
from pathlib import Path


def probe_jump_list_fixture(work):
    """Real OLE roundtrip, only in a fresh caller-owned synthetic workspace."""
    import struct
    import pythoncom
    from datetime import datetime, timezone
    from hashlib import sha256
    from orbit.collectors import historical_sources, sources
    path=Path(work)/'0123456789abcdef.automaticDestinations-ms'
    if os.path.lexists(path): raise ValueError('Fixture OLE déjà présente.')
    reference=r'D:\ORBIT_SYNTHETIC\fixture.txt'
    target=reference.encode('utf-16-le')
    header=bytearray(32); struct.pack_into('<III',header,0,3,1,0)
    entry=bytearray(130); struct.pack_into('<I',entry,88,1)
    struct.pack_into('<Q',entry,100,132223104000000000)
    struct.pack_into('<I',entry,108,0xffffffff)
    struct.pack_into('<H',entry,128,len(target)//2)
    payload=bytes(header+entry+target+b'\0'*4)
    pythoncom.CoInitialize()
    ole=stream=None
    try:
        ole=pythoncom.StgCreateDocfile(str(path),0x12,0)
        stream=ole.CreateStream('DestList',0x12,0,0)
        stream.Write(payload)
        stream=None
        ole.Commit(0)
    finally:
        stream=ole=None
        pythoncom.CoUninitialize()
    before=sha256(path.read_bytes()).digest()
    result=historical_sources.jump_list(path,sources.Rules())
    if (result.examined!=1 or result.ignored!=0 or result.limited or len(result.rows)!=1
            or result.rows[0].reference!=reference
            or result.rows[0].metadata_time!=datetime(2020,1,1,tzinfo=timezone.utc)
            or sha256(path.read_bytes()).digest()!=before):
        raise RuntimeError('Invariant OLE non satisfait.')
    return 1


def _finish(cleanup, primary):
    """Never replace the original diagnostic with a secondary cleanup failure."""
    try:
        cleanup()
    except Exception as exc:
        if primary is None:
            raise
        primary.add_note('Nettoyage secondaire : ' + type(exc).__name__)


@contextmanager
def _test_directory():
    # Only handlers created by this isolated self-test are owned here.
    logger = logging.getLogger('WindowsActivityExplorer.sources')
    previous = set(logger.handlers)
    directory = tempfile.TemporaryDirectory(prefix='orbit-selftest-')
    primary = None
    try:
        yield directory.name
    except BaseException as exc:
        primary = exc
        raise
    finally:
        def close_logs():
            for handler in list(logger.handlers):
                if handler not in previous:
                    logger.removeHandler(handler)
                    handler.close()
        try:
            _finish(close_logs, primary)
        except Exception as exc:
            primary = exc
            raise
        finally:
            _finish(directory.cleanup, primary)


def _close_window(window, app):
    window.set_close_to_tray(False)
    window.quit_application()
    deadline = time.monotonic() + 8
    while window._worker is not None and time.monotonic() < deadline:
        app.processEvents(); window.process_worker(); time.sleep(.02)
    if window._worker is not None:
        raise RuntimeError('Autotest fermeture worker échoué.')
    app.processEvents()


def probe_caption_controls(app):
    """Real Qt controls on an isolated window; native glass is not required."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QWidget, QVBoxLayout, QPushButton, QLabel
    from orbit.ui import liquid_glass
    host=QWidget()
    host.setWindowFlags(host.windowFlags() | Qt.WindowType.FramelessWindowHint)
    host.resize(480,160)
    layout=QVBoxLayout(host)
    grip=liquid_glass.add_titlebar(host,layout)
    layout.addWidget(grip)
    try:
        host.show(); app.processEvents()
        bar=host.findChild(QWidget,'LiquidTitleBar')
        title=bar.findChild(QLabel,'LiquidTitleText')
        assert bar.cursor().shape()==title.cursor().shape()==Qt.CursorShape.ArrowCursor
        buttons=[bar.findChild(QPushButton,name) for name in
                 ('LiquidMinimize','LiquidMaximize','LiquidClose')]
        for button in buttons:
            assert button.width()==46 and button.height()==32
            assert button.cursor().shape()==Qt.CursorShape.ArrowCursor
            assert button.focusPolicy()==Qt.FocusPolicy.TabFocus
            assert button.text()=='' and not button.grab().isNull()
        minimize,maximize,close=buttons
        assert maximize.accessibleName()=='Agrandir'
        QTest.mouseClick(maximize,Qt.MouseButton.LeftButton); app.processEvents()
        assert host.isMaximized() and maximize.accessibleName()=='Restaurer'
        QTest.mouseClick(maximize,Qt.MouseButton.LeftButton); app.processEvents()
        assert not host.isMaximized() and maximize.accessibleName()=='Agrandir'
        host.showMaximized(); app.processEvents()
        assert maximize.accessibleName()=='Restaurer'
        host.showNormal(); app.processEvents()
        assert maximize.accessibleName()=='Agrandir'
        QTest.mouseClick(minimize,Qt.MouseButton.LeftButton); app.processEvents()
        assert host.isMinimized()
        host.showNormal(); app.processEvents()
        QTest.mouseClick(close,Qt.MouseButton.LeftButton); app.processEvents()
        assert not host.isVisible()
    finally:
        host.close(); host.deleteLater(); app.processEvents()


def run(*, installation_only=False):
    # Must run before importing any application module that resolves storage.
    old = {name: os.environ.get(name) for name in ('LOCALAPPDATA','APPDATA','QT_QPA_PLATFORM')}
    try:
        with _test_directory() as tmp:
            for name in ('LOCALAPPDATA','APPDATA'):
                path=Path(tmp)/name; path.mkdir(); os.environ[name]=str(path)
            os.environ['QT_QPA_PLATFORM']='offscreen'
            # imports are intentional: validates the embedded native dependencies
            if os.name == 'nt':
                import win32gui, win32process, win32evtlog, win32com.client, pywintypes, pythoncom
            from PySide6.QtWidgets import QApplication
            from orbit.core import storage, analytics, history, explorer, explorer_workspace
            from orbit.collectors import sources, details
            from orbit.ui import main
            from orbit.ui.branding import app_icon
            from orbit.core.db import connection
            app=QApplication(['ORBIT-selftest'])
            if app_icon().isNull():
                raise RuntimeError('Icône absente dans le paquet.')
            # A self-test must never inspect the user's real Windows sources.
            for name in ('scan_recent_lnk','scan_recentdocs_registry','scan_jumplists'):
                setattr(sources,name,lambda _db:0)
            sources.watched_directories=lambda:[]
            # Exercise the startup worker with the actual Qt event loop and a
            # gated migration. The GUI event must fire while I/O is pending.
            from orbit.core import startup
            from orbit.core.worker import SerialWorker
            from threading import Event, get_ident
            from PySide6.QtCore import QTimer
            boot=SerialWorker(lazy=True)
            gate=Event(); owner=get_ident()
            def prepare():
                assert get_ident()!=owner
                if not gate.wait(2): raise RuntimeError('Boucle Qt bloquée au démarrage.')
                return startup.prepare()
            assert boot.submit('startup selftest',prepare)
            QTimer.singleShot(0,gate.set)
            deadline=time.monotonic()+8; prepared=None
            while prepared is None and time.monotonic()<deadline:
                app.processEvents(); prepared=boot.poll(); time.sleep(.02)
            if prepared is None: raise RuntimeError('Autotest démarrage sans réponse.')
            assert boot.close()
            if prepared.error is not None: raise prepared.error
            window=main.MainWindow(prepared_startup=prepared.value)
            primary = None
            try:
                if not Path(storage.DB_PATH).is_relative_to(Path(tmp)):
                    raise RuntimeError('Stockage de test non isolé.')
                with connection(storage.DB_PATH) as con:
                    assert con.execute('PRAGMA quick_check').fetchall()==[('ok',)]
                    assert con.execute('PRAGMA user_version').fetchone()[0]==storage.SCHEMA_VERSION
                assert history.query_page(storage.DB_PATH,history.Filters())[1]==0
                # Real Qt virtual dispatch: while finalizing, a close request
                # must be ignored, not accepted by QMainWindow's default handler.
                from PySide6.QtGui import QCloseEvent
                window._writer_finalizing=True
                try:
                    close_probe=QCloseEvent()
                    QApplication.sendEvent(window,close_probe)
                    if close_probe.isAccepted():
                        raise RuntimeError('Autotest dispatch closeEvent Qt échoué.')
                finally:
                    window._writer_finalizing=False
                if installation_only:
                    # Installation confirms startup; OLE, engine/exports and UI
                    # regression belong to independent ODK qualification.
                    window.show(); app.processEvents()
                    if not window.isVisible(): raise RuntimeError('Fenêtre de démarrage indisponible.')
                    return 0
                # New aggregate format on the isolated DB only. Importing the
                # native module above checks packaging, never queries real logs.
                import json
                aggregate=Path(tmp)/'aggregate.json'
                assert explorer.export_aggregate(storage.DB_PATH,aggregate,history.Filters())==0
                assert json.loads(aggregate.read_text(encoding='utf-8'))['format']==explorer.FORMAT
                from datetime import date
                from orbit.collectors import explorer_preview
                if os.name == 'nt':
                    assert probe_jump_list_fixture(Path(tmp)) == 1
                report=explorer_workspace.day_report(storage.DB_PATH,date.today())
                assert report['records']==0 and report['measured_seconds']==0
                # NEXUS runs on a separate synthetic DB in the actual packaged
                # process. No real history, browser profile or native URL access.
                from orbit.core import intelligence
                from datetime import datetime
                nexus_db=Path(tmp)/'nexus-fixture.db'
                storage.migrate_db(nexus_db)
                day=date(2026,12,8); instant=datetime(2026,12,8,12).timestamp()
                with connection(nexus_db) as c:
                    c.executemany('INSERT INTO events(shortcut_path,event_time,source,category,target_path,display_name) VALUES(?,?,?,?,?,?)',
                        [('fixture1',instant,details.CHROME,details.CAT_WEB,'https://example.test/secret','fixture'),
                         ('fixture2',instant-60,details.CHROME,details.CAT_WEB,'https://example.test/other','fixture')])
                request=intelligence.parse('web 7 jours source chrome',day)
                nexus=intelligence.investigate(nexus_db,request)
                assert nexus['current']['records']==2 and nexus['current']['entities'][0]['label']=='example.test'
                assert intelligence.investigate(nexus_db,request,rules=sources.Rules.parse('app:chrome.exe'))['current']['records']==0
                nexus_export=Path(tmp)/'nexus-report.json'
                assert intelligence.export_report(nexus_db,nexus_export,request)==2
                raw=nexus_export.read_text(encoding='utf-8')
                assert 'example.test' not in raw and 'secret' not in raw and json.loads(raw)['format']=='orbit.intelligence.aggregate.v2'
                # Prove the packaged NEXUS host uses the new engine, not a
                # leftover payload. Check association and privacy on synthetic data.
                from orbit.core import ENGINE_VERSION
                from orbit.collectors import live
                assert ENGINE_VERSION == '3.0.0-rc4'
                with connection(nexus_db) as c:
                    c.execute('INSERT INTO events(shortcut_path,event_time,source,category,target_path,display_name) VALUES(?,?,?,?,?,?)',
                        ('fixture3',instant-30,live.SOURCE,live.APP,r'C:\Synthetic\engine3.exe','engine3.exe'))
                combined=intelligence.parse('tout 7 jours',day)
                report3=intelligence.investigate(nexus_db,combined)
                pairs3=report3['current']['associations']['pairs']
                assert report3['current']['records']==3 and len(pairs3)==1 and pairs3[0]['count']==2
                assert {e['delta_seconds'] for e in pairs3[0]['examples']}=={30}
                assert 'ENGINE 3.0' in intelligence.text(report3)
                excluded3=intelligence.investigate(nexus_db,combined,rules=sources.Rules.parse('app:engine3.exe'))
                assert excluded3['current']['records']==2 and not excluded3['current']['associations']['pairs']
                assert 'associations' not in intelligence.aggregate(report3)['current']
                archive=Path(tmp)/'explorer-test.db'
                assert explorer_workspace.create_snapshot(storage.DB_PATH,archive)==(0,0)
                with connection(archive,readonly=True) as copy:
                    assert explorer_workspace.verify_projection(copy)==0
                folder=Path(tmp)/'explorer-fixture'; folder.mkdir()
                (folder/'fixture.txt').write_text('fixture',encoding='utf-8')
                assert explorer_preview.folder_preview(folder,sources.Rules())['rows'][0][:3]==('fixture.txt','Fichier',7)
                favorite=Path(tmp)/'test-favorites.json'
                assert explorer_workspace.save_favorite(favorite,'fixture')==['fixture']
                assert explorer_workspace.save_favorite(favorite,'fixture',remove=True)==[]
                assert window.export_button.text()=='Exporter'
                assert window.process_tree.columnCount()==9
                # Real Qt on synthetic rows only: no process enumeration.
                window._process_rows=[details.Process('child.exe',2,1,'test',age_seconds=2,parent_pid=1),details.Process('parent.exe',1,1,'test',age_seconds=20)]
                window.process_hierarchy.setChecked(True)
                window.render_processes()
                assert window.process_tree.topLevelItemCount()==1
                assert window.process_tree.topLevelItem(0).childCount()==1
                window.process_hierarchy.setChecked(False)
                assert window.process_tree.topLevelItemCount()==2
                window._process_rows=[]; window.render_processes()
                # Separate fixture for the new offline import and event tracks.
                sample=Path(tmp)/'History'; sample_db=Path(tmp)/'offline-import.db'
                storage.migrate_db(sample_db)
                stamp=int(time.time())-10
                with connection(sample) as c:
                    c.execute('CREATE TABLE urls(id INTEGER,url TEXT)')
                    c.execute('CREATE TABLE visits(id INTEGER,url INTEGER,visit_time INTEGER,transition INTEGER)')
                    c.execute("INSERT INTO urls VALUES(1,'https://example.com/private')")
                    c.execute('INSERT INTO visits VALUES(1,1,?,0)',(stamp*1000000+details.EPOCH_US,))
                batch=explorer_preview.prepare_browser_import(sample,'Edge',sources.Rules())
                assert details.commit_references(sample_db,batch).inserted==1
                assert details.commit_references(sample_db,batch).inserted==0
                from datetime import datetime
                report=analytics.query_view(analytics.ViewRequest(sample_db,'timeline',datetime.fromtimestamp(stamp).date(),event_tracks=True))
                assert report['tracks']['records']==1
                timeline=window.analytics_pages['timeline']
                timeline.present_analysis(report)
                assert timeline.table.columnCount()==5 and timeline.table.topLevelItemCount()==1
                assert not timeline.graph.grab().isNull()
                timeline.clear_analysis('Autotest terminé.')
                storage.clear_activity(sample_db)
                assert details.commit_references(sample_db,batch).inserted==0
                assert not window.collector.enabled
                assert not window.brand_label.pixmap().isNull()
                assert window._hidden_tabs=={'files','web','games','media'}
                assert not window._secondary_open
                # Real Qt: changing visibility is independent of collection consent.
                from orbit.ui import workspace
                window.change_hidden_tabs({'games','media'})
                assert window.nav_buttons['games'].isHidden() and window.nav_buttons['media'].isHidden()
                assert workspace.hidden_tabs(main.preferences.settings(), window._workspace_items)=={'games','media'}
                window.set_nav('media')
                assert window.current_view=='settings' and not window.collector.enabled
                window.change_hidden_tabs(set())
                assert not window.nav_buttons['games'].isHidden()
                window.set_nav('Tout')
                original_order = list(window._nav_order)
                assert not window.move_nav('games', 'Tout')
                assert window.move_nav('games', 'web')
                assert window._secondary_layout.indexOf(window.nav_buttons['games']) == 0
                window.change_hidden_tabs({'games'})
                assert not window._visibility_buttons['games'].isChecked()
                window.change_hidden_tabs(set())
                assert window._visibility_buttons['games'].isChecked()
                assert window._secondary_layout.indexOf(window.nav_buttons['games']) == 0
                assert window.change_nav_order(original_order)
                # Real Qt parses a synthetic VLC INI, never the user's profile.
                from PySide6.QtCore import QSettings
                fixture=Path(tmp)/'vlc-qt-interface.ini'
                fixture.write_text('[RecentsMRL]\nlist=file:///C:/Films/Example.mp4, file:///D:/Films/Other.mp4\n',encoding='utf-8')
                qt_settings=QSettings(str(fixture),QSettings.Format.IniFormat)
                qt_settings.setFallbacksEnabled(False)
                values=qt_settings.value('RecentsMRL/list',[],type=list)
                assert len(values)==2 and details.vlc_local_media(values[0])==r'C:\Films\Example.mp4'
                assert details.prepare_vlc(fixture,sources.Rules()).found==2
                config = main.preferences.settings()
                assert workspace.steam_setting(config) is None
                assert not workspace.enabled(config, workspace.AUTO_KEY)
                assert workspace.journal_on_open(config)
                assert window._auto_journal
                workspace.persist(config, workspace.AUTO_KEY, 'accepted-v1')
                assert workspace.enabled(main.preferences.settings(), workspace.AUTO_KEY)
                workspace.persist(config, workspace.AUTO_KEY, '')
                assert not workspace.enabled(main.preferences.settings(), workspace.AUTO_KEY)
                assert not workspace.journal_on_open(main.preferences.settings())
                # Explicitly disable the default journal in this isolated test
                # before attaching native workers: no real user observation.
                window._auto_journal=False
                # Exercise the new appearance controls on actual Qt, using only
                # the isolated INI. Do not modify the Windows theme or registry.
                from orbit.ui import theme
                original_appearance=window._appearance
                selected=theme.Appearance('light','#360832')
                assert window.change_appearance(selected)
                assert window._appearance_mode.currentText()=='Clair'
                assert theme.Appearance.parse(main.preferences.settings().value(theme.KEY,''))==selected
                assert theme.current()['bg']==theme.colors_for(selected)['bg']
                assert '#360832' in app.styleSheet()
                assert not window.brand_label.pixmap().isNull()
                # Render the actual settings switch on the isolated offscreen window.
                window.set_nav('settings')
                window.show(); app.processEvents()
                probe_caption_controls(app)
                # Real Qt raster test: opaque interior, clear corner and actual
                # intermediate alpha levels at normal and fractional DPI.
                from orbit.ui.liquid_glass import alpha_mask
                for dpr in (1.0,1.25,2.0):
                    mask=alpha_mask(100,80,dpr)
                    assert mask.pixelColor(0,0).alpha()==0
                    assert mask.pixelColor(mask.width()//2,mask.height()//2).alpha()==255
                    edge=int(28*dpr)+2
                    assert any(0<mask.pixelColor(x,y).alpha()<255
                               for x in range(edge) for y in range(edge))
                assert not window._auto_button.grab().isNull()
                # New controls are in the settings page, no longer in navigation.
                assert window.workspace_page.isAncestorOf(window.live_button)
                assert window.workspace_page.isAncestorOf(window.chrome_status)
                assert not window._sidebar_frame.isAncestorOf(window.live_button)
                # Operational commands are aligned in compact, labelled settings rows.
                for button in (window.live_button,window.collection_pause_button,window._settings_import_button,
                               window._settings_privacy_button,window._settings_diagnostics):
                    assert button.objectName()=='SettingAction'
                    assert button.parentWidget().objectName()=='SettingRow'
                    assert button.parentWidget().layout().stretch(0)==1
                # Test both modes and their real animated transition in Qt.
                window.set_sidebar_mode(False,animate=False)
                for collapsed in (True,False):
                    window.set_sidebar_mode(collapsed)
                    deadline=time.monotonic()+3
                    target=64 if collapsed else 232
                    while time.monotonic()<deadline:
                        app.processEvents()
                        if not window._sidebar_animating and window._sidebar_scroll.width()==target:
                            break
                        time.sleep(.01)
                    assert not window._sidebar_animating, 'Animation navigation non terminée'
                    scroll=window._sidebar_scroll
                    assert scroll.minimumWidth()==scroll.maximumWidth()==target, 'Contraintes de largeur navigation'
                    assert scroll.width()==target, f'Largeur navigation {scroll.width()} != {target}'
                    assert window.nav_buttons['Tout'].icon().isNull()!=collapsed
                    assert bool(window.nav_buttons['Tout'].text())!=collapsed
                assert window.change_glass(theme.Glass(True,'#360832',65))
                assert theme.Glass.parse(main.preferences.settings().value(theme.GLASS_KEY,''))==window._glass
                assert 'qlineargradient' in app.styleSheet()
                assert window._native_glass_status=='unsupported' # offscreen is not the native desktop
                assert 'opaque de secours' in window._glass_status.text()
                assert not window._liquid_prepared
                window.toggle_glass_renderer()
                assert window._glass.renderer=='blur'
                assert window._glass_renderer.text()=='Verre flouté'
                window._glass_density.setValue(20)
                window.commit_glass_density()
                assert window._glass.strength==20 and window._glass.renderer=='blur'
                window.toggle_glass_renderer()
                assert window._glass.renderer=='clear'
                assert window._glass_renderer.text()=='Opaque'
                window.toggle_glass_renderer()
                assert window._glass.renderer=='acrylic'
                assert window.change_glass(theme.Glass())
                assert window._native_glass_status=='disabled'
                window.hide(); window.set_nav('Tout')
                window.choose_appearance_mode('Système')
                assert window._appearance.mode=='system'
                assert window.change_appearance(original_appearance)
                assert not window.collector.enabled
                window.set_close_to_tray(False)
                if os.name == 'nt':
                    window.attach_worker()
                    # No optional reader starts a native thread until requested.
                    from orbit.ui import polling
                    assert window._chrome_reader._thread is None
                    assert window._process_reader._thread is None
                    assert all(lane.worker._thread is None for lane in window._reference_reader.lanes.values())
                    assert window._manual_reader.worker._thread is None
                    assert window._analytics_reader._worker._thread is None
                    deadline=time.monotonic()+8
                    while window._history_reader.busy and time.monotonic()<deadline:
                        app.processEvents(); window.process_worker(); time.sleep(.02)
                    assert not window._history_reader.busy
                    window.process_worker()
                    assert window.worker_timer.interval()==polling.IDLE_MS
                    values=[]
                    if not window.submit_job('selftest', lambda: history.query_page(storage.DB_PATH,history.Filters())[1], values.append):
                        raise RuntimeError('Impossible de soumettre une tâche au worker.')
                    assert window.worker_timer.interval()==polling.ACTIVE_MS
                    deadline=time.monotonic()+8
                    while window._worker.busy and time.monotonic()<deadline:
                        app.processEvents(); window.process_worker(); time.sleep(.02)
                    if values != [0]:
                        raise RuntimeError('Autotest worker échoué.')
                    # Exercise the actual Qt event loop and the latest-only reader.
                    stamp=time.time()
                    with connection(storage.DB_PATH) as con:
                        con.execute("INSERT INTO events(shortcut_path,event_time,source,display_name,target_path) VALUES(?,?,?,?,?)",
                                    ('selftest-only',stamp,'Synthétique','ORBIT_SYNTHETIC_PROBE',r'D:\Synthetic\ORBIT_SYNTHETIC_PROBE.mkv'))
                    # A blocked maintenance operation must leave the Qt owner
                    # able to process an event and deliver the completion.
                    from threading import Event, get_ident
                    from PySide6.QtCore import QTimer
                    gate=Event(); values=[]; errors=[]; owner=get_ident()
                    backup=Path(tmp)/'selftest-backup.db'
                    def maintenance():
                        assert get_ident()!=owner
                        if not gate.wait(2):
                            raise RuntimeError('Boucle Qt bloquée pendant la maintenance.')
                        return storage.backup_to(backup)
                    assert window.submit_maintenance('Autotest maintenance',maintenance,
                        lambda value: values.append((value,get_ident())),errors.append)
                    QTimer.singleShot(0,gate.set)
                    deadline=time.monotonic()+8
                    while window._worker.busy and time.monotonic()<deadline:
                        app.processEvents(); window.process_worker(); time.sleep(.02)
                    assert values==[(backup,owner)] and not errors
                    assert storage.backup_info(backup)==(1,0,storage.SCHEMA_VERSION)
                    # A blocked voluntary source reader must not block a
                    # writer job, and an invalidated batch must never commit.
                    from orbit.core.manual_reader import Task
                    gate=Event(); values=[]; writes=[]; errors=[]
                    def read_reference():
                        assert get_ident()!=owner
                        if not gate.wait(2): raise RuntimeError('Lecteur volontaire bloqué.')
                        return details.prepare_vlc_values(['C:/Synthetic/movie.mp4'],sources.Rules())
                    assert window._manual_reader.submit(Task(storage.DB_PATH,sources.EXCLUSIONS,read_reference,
                        lambda batch:writes.append(batch),values.append,errors.append))
                    assert window.submit_job('selftest writer',lambda:42,values.append)
                    deadline=time.monotonic()+8
                    while window._worker.busy and time.monotonic()<deadline:
                        app.processEvents(); window.process_worker(); time.sleep(.02)
                    assert values==[42] and not writes and not errors
                    window._manual_reader.invalidate(); gate.set()
                    deadline=time.monotonic()+8
                    while window._manual_reader.busy and time.monotonic()<deadline:
                        app.processEvents(); window.process_worker(); time.sleep(.02)
                    assert not window._manual_reader.busy and not writes and not errors
                    window.search.setText('ORBIT_NOT_PRESENT')
                    window.filters_changed()
                    window.search.setText('ORBIT_SYNTHETIC_PROBE')
                    window.filters_changed()
                    deadline=time.monotonic()+8
                    while window._history_reader.busy and time.monotonic()<deadline:
                        app.processEvents(); window.process_worker(); time.sleep(.02)
                    if (window._history_reader.busy or window._displayed_filters is None
                        or window._displayed_filters.term!='ORBIT_SYNTHETIC_PROBE'
                        or '1 / 1 traces' not in window.count_label.text()):
                        raise RuntimeError('Autotest recherche asynchrone Qt échoué.')
                    # Annex Qt smoke: actual panel, exact range and shortcuts.
                    from orbit.ui import annex
                    assert window._inspector.isHidden()
                    item=window.tree.topLevelItem(0).child(0)
                    window.show_details(item)
                    assert not window._inspector.isHidden() and window._inspected is not None
                    assert window._inspector_labels['Élément'].text()=='ORBIT_SYNTHETIC_PROBE'
                    assert item.text(2)==r'D:\Synthetic\ORBIT_SYNTHETIC_PROBE.mkv'
                    assert window._inspector_labels['Lecteur enregistré'].text()=='D:'
                    assert window._inspector_actions['path_history'].isEnabled()
                    assert window._inspector_actions['same_name'].isEnabled()
                    assert 'current_target' in window._inspector_actions
                    assert len(window._shortcuts)==7
                    window.close_inspector(); assert window._inspector.isHidden()
                    window.open_timed_history(stamp-1,stamp+1)
                    deadline=time.monotonic()+8
                    while window._history_reader.busy and time.monotonic()<deadline:
                        app.processEvents(); window.process_worker(); time.sleep(.02)
                    assert not window._history_reader.busy and isinstance(window._displayed_filters,annex.TimedFilters)
                    assert any('ORBIT_SYNTHETIC_PROBE' in window.tree.topLevelItem(i).child(j).text(1)
                        for i in range(window.tree.topLevelItemCount()) for j in range(window.tree.topLevelItem(i).childCount()))
                    window.clear_timed_range()
                    # Qt real: analytics must render from the background result,
                    # not a SQL call on the GUI. Exercise all three page types.
                    from datetime import date
                    from PySide6.QtCore import QDate
                    selected=date.fromtimestamp(stamp)
                    for key in ('stats','timeline','calendar'):
                        page=window.analytics_pages[key]
                        page.day.setDate(QDate(selected.year,selected.month,selected.day))
                        window.set_nav(key)
                        deadline=time.monotonic()+8
                        while window._analytics_reader.busy and time.monotonic()<deadline:
                            app.processEvents(); window.process_worker(); time.sleep(.02)
                        if window._analytics_reader.busy or '1 traces datées' not in page.metrics.text():
                            raise RuntimeError('Autotest analyse asynchrone Qt échoué : '+key)
                    # A separate measured foreground sample, not the event trace.
                    from orbit.core import analytics
                    a,b=analytics.day_bounds(selected)
                    analytics.record_interval(storage.DB_PATH,'synthetic-screen','probe.exe',a+10,a+12)
                    page=window.analytics_pages['stats']
                    window.set_nav('stats'); page.stat_view.setCurrentText('Temps d’écran')
                    deadline=time.monotonic()+8
                    while window._analytics_reader.busy and time.monotonic()<deadline:
                        app.processEvents(); window.process_worker(); time.sleep(.02)
                    assert not window._analytics_reader.busy and '0 h 00 min 02 s' in page.metrics.text()
                    assert page.table.columnCount()==5 and page.graph.mode=='screen'
                    window.set_nav('Tout')
                    # Confirm actual Qt dispatch remains responsive while the
                    # writer finalizer is waiting. The finalizer itself performs
                    # no SQLite work; the normal stop still flushes the buffer.
                    gate=Event(); entered=Event(); released=[]
                    def finalizer():
                        entered.set()
                        released.append(gate.wait(3))
                    window._worker._finalize=finalizer
                    def release_finalizer():
                        if entered.is_set(): gate.set()
                        else: QTimer.singleShot(10,release_finalizer)
                    QTimer.singleShot(10,release_finalizer)
                    _close_window(window,app)
                    if released != [True]:
                        raise RuntimeError('Boucle Qt bloquée pendant la finalisation du moteur.')

            except BaseException as exc:
                primary = exc
                raise
            finally:
                if not getattr(window,'_writer_shutdown_confirmed',False):
                    _finish(lambda: _close_window(window, app), primary)
        return 0
    finally:
        for name,value in old.items():
            if value is None: os.environ.pop(name,None)
            else: os.environ[name]=value
