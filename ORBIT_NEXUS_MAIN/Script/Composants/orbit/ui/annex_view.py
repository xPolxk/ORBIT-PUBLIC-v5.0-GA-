"""Annex UI: explicit inspector, command palette, compact filter controls."""
import ntpath
import time
from datetime import datetime
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QShortcut, QKeySequence
from PySide6.QtWidgets import (QApplication,QWidget,QLabel,QPushButton,QVBoxLayout,QHBoxLayout,QScrollArea,QDialog,QLineEdit,QTreeWidget,QTreeWidgetItem,QSplitter,QFileDialog,QMessageBox,QComboBox)
from orbit.ui import annex, polling, responsiveness
from orbit.ui.navigation import nav_icon
from orbit.ui import theme
from orbit.core import history, storage, explorer_workspace, trace_paths, volume_probe
from orbit.core.manual_reader import Task
from orbit.collectors import sources, details


class AnnexMixin:
    def build_inspector(self):
        self._inspected = None
        self._inspector_generation = 0
        panel = QWidget(); panel.setObjectName('SettingRow')
        panel.setMinimumWidth(240)
        layout = QVBoxLayout(panel)
        title=QHBoxLayout(); title.addWidget(QLabel('Détail de la trace'),1)
        close=QPushButton('Fermer'); close.clicked.connect(self.close_inspector); title.addWidget(close); layout.addLayout(title)
        area=QScrollArea(); area.setObjectName('LiquidInspectorScroll'); area.setWidgetResizable(True)
        area.viewport().setObjectName('LiquidInspectorViewport')
        body=QWidget(); body.setObjectName('LiquidInspectorBody'); content=QVBoxLayout(body)
        self._inspector_labels={}
        for name in ('Élément','Date indicative','Chemin','Nature du chemin','Lecteur enregistré','Catégorie','Source','Fiabilité','Remarque','Provenance'):
            label=QLabel(name); label.setObjectName('Subtle'); content.addWidget(label)
            value=QLabel(''); value.setTextFormat(Qt.PlainText); value.setWordWrap(True); value.setTextInteractionFlags(Qt.TextSelectableByMouse); content.addWidget(value)
            self._inspector_labels[name]=value
        self._inspector_actions={}
        self._context_minutes=QComboBox(); self._context_minutes.addItems(['±5 min','±15 min','±30 min']); self._context_minutes.setCurrentIndex(1)
        self._context_minutes.setAccessibleName('Plage autour de la trace')
        content.addWidget(QLabel('Plage autour de la trace')); content.addWidget(self._context_minutes)
        for key,label,fn in [('location','Ouvrir l’emplacement',self.inspect_location),('copy','Copier le chemin',self.inspect_copy),('around','Autour de ce moment',self.inspect_around),('path_history','Historique de ce chemin',self.inspect_path_history),('same_name','Même nom, autres chemins',self.inspect_same_name),('current_target','Vérifier la cible actuelle',self.inspect_current_target),('vlc_refs','Médias référencés par VLC',self.inspect_vlc_refs),('archive','Archiver cette trace',lambda: self.inspect_archive(False)),('restore','Annuler l’archivage manuel',lambda: self.inspect_archive(True))]:
            button=QPushButton(label); button.clicked.connect(fn); content.addWidget(button); self._inspector_actions[key]=button
        self._around=QLabel(''); self._around.setTextFormat(Qt.PlainText); self._around.setWordWrap(True); self._around.setTextInteractionFlags(Qt.TextSelectableByMouse); content.addWidget(self._around)
        content.addStretch(); area.setWidget(body); layout.addWidget(area,1)
        self._inspector=panel; panel.hide()
        splitter=QSplitter(Qt.Horizontal); splitter.setObjectName('HistorySplitter'); splitter.addWidget(self.tree); splitter.addWidget(panel); splitter.setStretchFactor(0,1); splitter.setStretchFactor(1,0); splitter.setChildrenCollapsible(False); panel.hide()
        self._inspector_splitter=splitter
        self._inspector_width=350
        self._annex_icon_cache={}
        splitter.splitterMoved.connect(self.remember_inspector_width)
        return splitter

    def remember_inspector_width(self,*_):
        if self._inspected is not None and self._inspector.isVisible():
            self._inspector_width=max(240,min(600,self._inspector.width()))

    def close_inspector(self,*_):
        self._inspected=None; self._inspector_generation+=1
        self._inspector.hide(); self._around.clear()
        for label in self._inspector_labels.values(): label.clear()

    def inspect_item(self,item):
        if getattr(self,'_displayed_filters',None) is None or item is None or item.parent() is None: return
        data=item.data(1,Qt.UserRole); fields=annex.inspector_fields(data)
        event_id=item.data(2,Qt.UserRole)
        if not fields or type(event_id) is not int: return
        stamp=item.data(3,Qt.UserRole)
        self._inspector_generation+=1
        self._inspected=(storage.DB_PATH,event_id,tuple(data),stamp)
        for key,value in fields: self._inspector_labels[key].setText(str(value or '—'))
        self._around.clear()
        path=data[2]; imported=data[4] in details.IMPORT_SOURCES
        # No probing the filesystem; imported references never open automatically.
        self._inspector_actions['location'].setEnabled(bool(not imported and annex.local_drive_path(path)))
        self._inspector_actions['copy'].setEnabled(bool(path))
        self._inspector_actions['path_history'].setEnabled(trace_paths.can_investigate(path,data[3]))
        self._inspector_actions['same_name'].setEnabled(bool(data[3]!=details.CAT_WEB and volume_probe.probe_path(path) and ntpath.basename(path)))
        self._inspector_actions['current_target'].setEnabled(bool(not imported and data[3]!=details.CAT_WEB and volume_probe.probe_path(path)))
        self._inspector_actions['vlc_refs'].setVisible(trace_paths.is_vlc_process(path,data[4],data[3]))
        self._inspector_actions['around'].setEnabled(type(stamp) in (int,float) and stamp>0 and history.event_datetime(stamp) is not None)
        self._inspector.show()
        self._inspector_splitter.setSizes([max(300,self._inspector_splitter.width()-self._inspector_width),self._inspector_width])

    def valid_inspected(self):
        item=self._inspected
        return item if item and item[0]==storage.DB_PATH and self._displayed_filters is not None else None

    def inspect_location(self,*_):
        item=self.valid_inspected()
        if item: self.open_metadata_location(item[2])

    def open_metadata_location(self,data):
        if not isinstance(data,(list,tuple)) or len(data)!=7: return
        path=data[2]
        if not annex.local_drive_path(path) or data[4] in details.IMPORT_SOURCES: return
        from orbit.ui.main import open_path
        from orbit.collectors import live
        parent=path if data[3] in (sources.CAT_FOLDER,live.FOLDER,live.FOLDER_GONE) else ntpath.dirname(path)
        if parent: open_path(parent)

    def selected_location_annex(self,*_):
        item=self.tree.currentItem()
        if self._displayed_filters is not None and item is not None and item.parent() is not None: self.open_metadata_location(item.data(1,Qt.UserRole))

    def inspect_copy(self,*_):
        item=self.valid_inspected()
        if item and item[2][2]:
            QApplication.clipboard().setText(item[2][2]); self.status.setText('Chemin copié.')

    def inspect_archive(self,restore):
        item=self.valid_inspected()
        if item: (self.restore_selected_archive if restore else self.archive_selected)([item[1]])

    def inspect_around(self,*_):
        item=self.valid_inspected()
        if not item: return
        db,pivot_id,_,stamp=item
        if type(stamp) not in (int,float) or stamp<=0: return
        minutes={'±5 min':5,'±15 min':15,'±30 min':30}.get(self._context_minutes.currentText(),15)
        def render(result):
            rows,truncated=result
            lines=[f'Autour de ce moment · toutes sources · ±{minutes} min', 'Proximité temporelle, pas lien de causalité.']
            for path,ts,source,name,cat,rel,note,rid in rows:
                dt=history.event_datetime(ts)
                marker='► Trace sélectionnée · ' if rid==pivot_id else ''
                lines.append(marker+(f'{dt:%d/%m %H:%M:%S} · {name or cat or "—"} · {source}' if dt else f'— · {name or cat or "—"} · {source}'))
            if truncated: lines.append('Aperçu limité aux 200 traces les plus proches, avec la trace sélectionnée incluse.')
            if not rows: lines.append('Aucune trace datée dans cette plage.')
            return '\n'.join(lines)
        self.inspect_read_preview(item,lambda:annex.context_rows(db,stamp,pivot_id=pivot_id,minutes=minutes),render)

    def inspect_same_name(self,*_):
        item=self.valid_inspected()
        if not item or item[2][3]==details.CAT_WEB or not volume_probe.probe_path(item[2][2]): return
        def render(result):
            rows,truncated=result
            lines=['Même nom enregistré, autres chemins — aucune identité de fichier déduite.']
            for path,stamp,source,name,cat,rel,note in rows:
                dt=history.event_datetime(stamp)
                lines.append(f'{dt:%d/%m/%Y %H:%M:%S}' if dt else history.UNKNOWN_DATE)
                lines.append(f'{path} · {source}')
            if truncated: lines.append('Aperçu limité à 100 traces.')
            if not rows: lines.append('Aucun autre chemin enregistré avec ce nom exact.')
            return '\n'.join(lines)
        self.inspect_read_preview(item,lambda:trace_paths.basename_rows(item[0],item[2][2]),render)

    def inspect_current_target(self,*_):
        item=self.valid_inspected()
        if not item: return
        data=item[2]; rules=sources.EXCLUSIONS
        if data[4] in details.IMPORT_SOURCES or data[3]==details.CAT_WEB or not volume_probe.probe_path(data[2]) or rules.folders or rules.excludes(data[2],data[1]):
            self._around.setText('Cible non qualifiée ou exclusions actives.'); return
        self.inspect_read_preview(item,lambda:volume_probe.inspect_current(data[2],rules,data[1]),volume_probe.describe)

    def inspect_read_preview(self,item,read,render):
        if self._collection_paused or not self.worker_idle():
            self._around.setText('Lecture indisponible pendant une autre opération ou la pause.'); return
        self._inspector_generation+=1
        generation=self._inspector_generation
        def current(): return self._inspector_generation==generation and self.valid_inspected()==item and self.current_view=='history'
        def done(result):
            if current(): self._around.setText(render(result))
        def failed(_):
            if current(): self._around.setText('Lecture indisponible, cible absente ou non qualifiée.')
        reader=self._manual_reader
        if reader is not None and reader.submit(Task(item[0],sources.EXCLUSIONS,read,lambda value:value,done,failed)):
            self._around.setText('Lecture en arrière-plan…'); polling.set_active(self,True)
        else: self._around.setText('Une autre lecture est en cours.')

    def inspect_path_history(self,*_):
        self.inspect_recorded_paths(False)

    def inspect_vlc_refs(self,*_):
        self.inspect_recorded_paths(True)

    def inspect_recorded_paths(self,vlc):
        item=self.valid_inspected()
        if not item: return
        db,_,data,_=item
        path=data[2]
        if vlc:
            if not trace_paths.is_vlc_process(path,data[4],data[3]): return
        elif not trace_paths.can_investigate(path,data[3]): return
        if self._collection_paused or not self.worker_idle():
            self._around.setText('Lecture indisponible pendant une autre opération ou la pause.'); return
        self._inspector_generation+=1
        generation=self._inspector_generation
        def current(): return self._inspector_generation==generation and self.valid_inspected()==item and self.current_view=='history'
        def done(result):
            if not current(): return
            if vlc:
                rows,truncated=result
            else:
                rows,truncated=result['rows'],result['limited']
            lines=['Médias VLC déjà importés — aucun lien établi avec cette fenêtre.' if vlc else 'Historique du chemin enregistré — comparaison littérale, pas identité de fichier.']
            if vlc: lines.append('Pour enrichir cette liste : Ctrl+K > Importer VLC (consentement manuel).')
            else:
                from orbit.core import explorer
                lines.append(f"{result['total']} références enregistrées · {result['dated']} datées · {result['unknown']} sans date qualifiée.")
                lines.append('Bornes par source (UTC, dates des traces et non des ouvertures) :')
                for sid,count,dated,first,last in result['sources']:
                    a=explorer.utc_stamp(first); b=explorer.utc_stamp(last)
                    span=f'{a:%d/%m/%Y %H:%M:%S} → {b:%d/%m/%Y %H:%M:%S}' if a and b else 'dates inconnues'
                    lines.append(f'{explorer.LABELS[sid]} · {count} références, {dated} datées · {span}')
                lines.append('Dernières références datées, puis dates inconnues :')
            for target,ts,source,name,cat,rel,note in rows:
                dt=history.event_datetime(ts)
                lines.append(f'{dt:%d/%m/%Y %H:%M:%S}' if dt else history.UNKNOWN_DATE)
                lines.append(f'{target or name or "—"} · {source}')
            if truncated: lines.append('Aperçu limité aux 100 premières traces.')
            if not rows: lines.append('Aucune référence enregistrée correspondante.')
            self._around.setText('\n'.join(lines))
        def failed(_):
            if current(): self._around.setText('Lecture indisponible.')
        reader=self._manual_reader
        if reader is not None and reader.submit(Task(db,sources.EXCLUSIONS,lambda:trace_paths.recorded_rows(db,vlc=True) if vlc else trace_paths.path_history_summary(db,path),lambda value:value,done,failed)):
            self._around.setText('Lecture en arrière-plan…'); polling.set_active(self,True)
        else: self._around.setText('Une autre lecture est en cours.')

    def update_selection_actions(self,*_):
        self._selection_actions.setVisible(bool(self.selected_event_ids()))

    def update_filter_chips(self):
        chips=dict(annex.filter_chips(self.scope_filter.currentText(),self.period.currentText(),self.source_filter.currentText(),self.reliability_filter.currentText()))
        for key,attr in (("application","application_filter"),("event","event_filter")):
            combo=getattr(self,attr,None)
            if combo is not None and combo.currentText() not in ("", "Tout"): chips[key]=combo.currentText()
        for key,button in self._filter_chips.items():
            value=chips.get(key,''); button.setText(value + (' ×' if key!='scope' else ' ▾'))
            button.setVisible(key in chips)
        span=getattr(self,'_timed_range',None)
        self._range_chip.setVisible(span is not None)
        if span: self._range_chip.setText(f'Plage {datetime.fromtimestamp(span[0]):%H:%M}–{datetime.fromtimestamp(span[1]):%H:%M} ×')

    def toggle_filters(self,*_):
        self._advanced_filters.setVisible(not self._advanced_filters.isVisible())

    def install_annex_shortcuts(self):
        self._shortcuts=[]
        for key,action in [('Ctrl+F','search'),('F5','refresh'),('Space','inspect'),('Escape','escape'),('Delete','archive'),('Ctrl+E','export'),('Ctrl+K','palette')]:
            shortcut=QShortcut(QKeySequence(key),self.tree if action in ('inspect','archive') else self)
            if action in ('inspect','archive'): shortcut.setContext(Qt.WidgetWithChildrenShortcut)
            shortcut.setAutoRepeat(False); shortcut.activated.connect(lambda action=action:self.annex_shortcut(action)); self._shortcuts.append(shortcut)

    def annex_shortcut(self,action):
        focus=QApplication.focusWidget()
        tree_focus=focus is self.tree or (focus is not None and self.tree.isAncestorOf(focus))
        if action=='palette': self.show_command_palette(); return
        if action=='search':
            if self.current_view!='history' and 'Tout' not in self._hidden_tabs: self.set_nav('Tout')
            if self.current_view=='history': self.search.setFocus()
            return
        if self.current_view!='history': return
        if action=='escape':
            if self._inspected is not None: self.close_inspector()
            elif focus is self.search: self.search.clear()
        elif action=='inspect' and tree_focus: self.show_details(self.tree.currentItem())
        elif action=='archive' and tree_focus and self.selected_event_ids(): self.archive_selected()
        elif action=='refresh': self.manual_refresh()
        elif action=='export' and not isinstance(focus,QLineEdit): self.export_csv()

    def command_registry(self):
        return {'Analyse locale INTELLIGENCE':self.intelligence_workspace,'Exporter un rapport INTELLIGENCE':lambda:self.intelligence_workspace(True),'Mesurer la réactivité (8 s)':self.measure_ui_responsiveness,'Dernière mesure de réactivité':self.show_ui_responsiveness,'Actualiser':self.manual_refresh,'Exporter la sélection':self.export_selected_annex,'Résumé de semaine':self.show_weekly_annex,'Activité par dossier':self.show_project_annex,'Exporter l’historique filtré':self.export_csv,'Paramètres':lambda:self.set_nav('settings'),'Statistiques':lambda:self.set_nav('stats'),'Chronologie':lambda:self.set_nav('timeline'),'Reconstruire une journée':self.explorer_day,'Comparer deux journées':self.explorer_compare_days,'Créer une archive EXPLORER':self.explorer_archive,'Consulter une archive EXPLORER':lambda:self.explorer_day(True),'Enregistrer cette recherche':lambda:self.explorer_favorite('save'),'Ouvrir une recherche enregistrée':lambda:self.explorer_favorite('open'),'Supprimer une recherche enregistrée':lambda:self.explorer_favorite('remove'),'Couverture des traces filtrées':self.show_coverage,'Importer Chrome':lambda:self.import_details('web'),'Synchronisation Chrome':self.configure_chrome_sync,'Importer Steam':lambda:self.import_details('games'),'Importer VLC':lambda:self.import_details('media'),'Importer les signaux System':self.import_system_events,'Aperçu du journal système':lambda:self.show_system_preview(False),'Aperçu EVTX local':lambda:self.show_system_preview(True),'Explorer un dossier local':self.explorer_folder,'Aperçu UserAssist (compte courant)':self.explorer_userassist,'Aperçu Jump List (copie locale)':self.explorer_jump_list,'Aperçu Edge hors ligne':lambda:self.explorer_browser('Edge'),'Aperçu Firefox hors ligne':lambda:self.explorer_browser('Firefox'),'Importer Edge hors ligne':lambda:self.explorer_browser('Edge',persist=True),'Importer Firefox hors ligne':lambda:self.explorer_browser('Firefox',persist=True),'Instantané matériel':self.explorer_hardware,'Exclusions locales':self.edit_exclusions,'Réduire les anciennes URL Chrome':self.redact_chrome,'Oublier un domaine Chrome':self.forget_chrome_domain,'Désactiver et effacer Chrome':self.disable_forget_chrome,'Copies temporaires Chrome':self.cleanup_chrome_temps,'Ce que ORBIT enregistre':self.show_privacy,'Choisir le stockage':self.choose_storage,'Mode SQLite':self.edit_wal,'Seuil d’inactivité':self.edit_idle,'Créer une sauvegarde':self.backup_history,'Restaurer une sauvegarde':self.restore_history,'Intégrité de la base':self.database_info,'Effacer l’historique':self.clear_history,'Archiver tout le récent':self.archive_all_recent}

    def show_ui_responsiveness(self,*_):
        QMessageBox.information(self,'Réactivité de l’interface',getattr(self,'_last_ui_probe_summary','Aucune mesure dans cette session.'))

    def measure_ui_responsiveness(self,*_):
        if getattr(self,'_latency_probe',None) is not None: return
        probe=responsiveness.EventLoopProbe(time.monotonic())
        self._latency_probe=probe
        timer=QTimer(self); timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._latency_probe_timer=timer
        self.status.setText('Mesure UI 8 s : utilisez ORBIT normalement.')
        def tick():
            if not probe.tick(time.monotonic()): return
            timer.stop(); timer.deleteLater()
            self._latency_probe=None; self._latency_probe_timer=None
            self._last_ui_probe_summary=probe.summary()
            if self._quitting: return
            if QApplication.activeModalWidget() is None and QApplication.activePopupWidget() is None:
                QMessageBox.information(self,'Réactivité de l’interface',self._last_ui_probe_summary)
            else: self.status.setText(self._last_ui_probe_summary)
        timer.timeout.connect(tick); timer.start(responsiveness.PROBE_INTERVAL_MS)

    def show_command_palette(self,*_):
        if self._quitting: return
        commands=self.command_registry()
        dialog=QDialog(self); dialog.setWindowTitle('Commandes ORBIT · Ctrl+K'); dialog.resize(510,400)
        layout=QVBoxLayout(dialog); field=QLineEdit(); field.setPlaceholderText('Rechercher une commande…'); layout.addWidget(field)
        choices=QTreeWidget(); choices.setColumnCount(1); choices.setHeaderHidden(True); choices.setRootIsDecorated(False); layout.addWidget(choices,1)
        chosen=[]
        def update(text):
            choices.clear()
            for name in annex.ranked_commands(text,commands): choices.addTopLevelItem(QTreeWidgetItem([name]))
            if choices.topLevelItemCount(): choices.setCurrentItem(choices.topLevelItem(0))
        def accept(*_):
            item=choices.currentItem()
            if item is not None and item.text(0) in commands:
                chosen.append(item.text(0)); dialog.accept()
        field.textChanged.connect(update); field.returnPressed.connect(accept); choices.itemDoubleClicked.connect(accept)
        run=QPushButton('Exécuter'); run.clicked.connect(accept); layout.addWidget(run)
        update(''); field.setFocus(); dialog.exec()
        if chosen: commands[chosen[0]]()

    def generic_trace_icon(self,category):
        # Packaged icons, never QFileInfo/SHGetFileInfo on user paths. Fixed key set.
        from orbit.collectors import live
        key= 'folders' if category in (sources.CAT_FOLDER,live.FOLDER,live.FOLDER_GONE) else 'apps' if category in (sources.CAT_APP,live.APP,live.APP_GONE) else 'web' if category in (details.CAT_WEB,details.CAT_DOWNLOAD,live.BROWSER,live.BROWSER_GONE) else 'games' if category==details.CAT_GAME else 'media' if category==details.CAT_MEDIA else 'files'
        light=theme.current().get('bg')=='#f7f8fa'
        cache_key=(key,light)
        if cache_key not in self._annex_icon_cache: self._annex_icon_cache[cache_key]=nav_icon(key,light)
        return self._annex_icon_cache[cache_key]

    def build_annex_toast(self):
        self._annex_toast=QLabel(''); self._annex_toast.setObjectName('SettingRow'); self._annex_toast.setWordWrap(True); self._annex_toast.setTextFormat(Qt.PlainText); self._annex_toast.hide()
        self._annex_toast_timer=QTimer(self); self._annex_toast_timer.setSingleShot(True); self._annex_toast_timer.timeout.connect(self._annex_toast.hide)
        return self._annex_toast

    def notify_annex(self,text):
        self.status.setText(text); self._annex_toast.setText(text); self._annex_toast.show(); self._annex_toast_timer.start(5000)

    def export_selected_annex(self,*_):
        ids=tuple(self.selected_event_ids())
        if self.current_view!='history' or not ids or not self.worker_idle(): return
        db=storage.DB_PATH
        answer=QMessageBox.question(self,'Exporter la sélection','Exporter les traces sélectionnées en CSV sans noms, chemins ni remarques ? Les dates, catégories et sources restent visibles.',QMessageBox.Yes|QMessageBox.No,QMessageBox.No)
        if answer!=QMessageBox.Yes: return
        path,_=QFileDialog.getSaveFileName(self,'Exporter la sélection','selection_orbit.csv','CSV (*.csv)')
        if not path or not self.worker_idle() or db!=storage.DB_PATH or tuple(self.selected_event_ids())!=ids: return
        self.submit_maintenance('Export sélection',lambda:annex.export_selection(db,path,ids),lambda count:self.notify_annex(f'{count} trace(s) exportée(s).'),lambda _:QMessageBox.warning(self,'Export impossible','La sélection a changé ou la destination est inaccessible.'))

    def build_stats_annex(self,page):
        controls=QHBoxLayout()
        week=QPushButton('Résumé de semaine'); week.clicked.connect(self.show_weekly_annex); controls.addWidget(week)
        project=QPushButton('Activité par dossier'); project.clicked.connect(self.show_project_annex); controls.addWidget(project); controls.addStretch()
        page.layout().insertLayout(2,controls)
        self._annex_summary=QLabel(''); self._annex_summary.setTextFormat(Qt.PlainText); self._annex_summary.setWordWrap(True); self._annex_summary.setTextInteractionFlags(Qt.TextSelectableByMouse); self._annex_summary.hide(); page.layout().insertWidget(3,self._annex_summary)

    def run_stats_annex(self, operation, formatter):
        if self.current_view!='stats': return
        if self._collection_paused or not self.worker_idle():
            self._annex_summary.setText('Lecture indisponible pendant une autre opération ou la pause.'); self._annex_summary.show(); return
        db=storage.DB_PATH; req=self.analytics_pages['stats'].current_request()
        def current(): return self.current_view=='stats' and storage.DB_PATH==db and self.analytics_pages['stats'].current_request()==req
        def done(result):
            if current(): self._annex_summary.setText(formatter(result)); self._annex_summary.show()
        def failed(_):
            if current(): self._annex_summary.setText('Analyse indisponible.'); self._annex_summary.show()
        if self._manual_reader is not None and self._manual_reader.submit(Task(db,sources.EXCLUSIONS,operation,lambda v:v,done,failed)):
            self._annex_summary.setText('Analyse en arrière-plan…'); self._annex_summary.show(); polling.set_active(self,True)
        else: self._annex_summary.setText('Une autre lecture est en cours.'); self._annex_summary.show()

    def show_weekly_annex(self,*_):
        if self.current_view!='stats': self.set_nav('stats')
        if self.current_view!='stats': return
        req=self.analytics_pages['stats'].current_request()
        if req is None: return
        db=storage.DB_PATH
        def format_week(result):
            from orbit.core.analytics import duration
            lines=[f"7 jours jusqu’au {req.day:%d/%m/%Y} · {result['counts'][1]} traces datées (précédents : {result['counts'][0]})", f"Durées au premier plan : {duration(result['current_seconds'])} / {duration(result['previous_seconds'])} précédemment",f"Jours avec durée mesurée : {result['current_days']}/7 et {result['previous_days']}/7. Couverture continue non établie : aucune tendance certaine.", 'Applications mesurées ici, absentes de la semaine précédente : '+(', '.join(result['new_apps']) or 'aucune')+('…' if result['more_apps'] else ''), 'Fichiers les plus référencés :']
            lines.extend(f'{ntpath.basename(path) or path} · {count} traces' for path,count in result['files'])
            return '\n'.join(lines)
        self.run_stats_annex(lambda:annex.weekly_summary(db,req.day),format_week)

    def show_project_annex(self,*_):
        if self.current_view!='stats': self.set_nav('stats')
        if self.current_view!='stats': return
        root=QFileDialog.getExistingDirectory(self,'Choisir un dossier racine (activité référencée)')
        if not root: return
        db=storage.DB_PATH
        self.run_stats_annex(lambda:annex.project_activity(db,root),lambda counts:f'Dossier : {root}\n{counts[0]} références, dont {counts[1] or 0} datées. Comparaison lexicale des chemins locaux non ambigus enregistrés ; aucun accès au dossier, aucun temps attribué.')

    def clear_timed_range(self,*_):
        self._timed_range=None; self.filters_changed()

    def period_changed_annex(self,*_):
        self._timed_range=None; self.filters_changed()

    def open_timed_history(self,start,end):
        if 'Tout' in self._hidden_tabs or not 0<start<end: return
        self.set_nav('Tout'); self.reset_filters(); self.scope_filter.blockSignals(True)
        self.scope_filter.setCurrentIndex(2); self.scope_filter.blockSignals(False)
        self._timed_range=(start,end); self.filters_changed()

    def present_favorite_chips(self,items):
        while self._favorites_layout.count():
            item=self._favorites_layout.takeAt(0)
            if item.widget() is not None: item.widget().deleteLater()
        for term in items[:4]:
            button=QPushButton(term[:30]+('…' if len(term)>30 else '')); button.setAccessibleName('Recherche enregistrée : '+term); button.clicked.connect(lambda checked=False,term=term:self.search.setText(term)); self._favorites_layout.addWidget(button)
        manage=QPushButton('Gérer les favoris…'); manage.clicked.connect(lambda:self.explorer_favorite('open')); self._favorites_layout.addWidget(manage)
        self._favorites_layout.addStretch(); self._favorites_panel.show()
        self.status.setText(f'{len(items)} recherche(s) enregistrée(s) ; les quatre premières sont affichées.')

    def load_favorite_chips(self,*_):
        if self._favorites_panel.isVisible(): self._favorites_panel.hide(); return
        if self._collection_paused or not self.worker_idle(): return
        db=storage.DB_PATH; path=storage.DATA_DIR/'explorer-searches.json'
        def done(items):
            if self.current_view=='history' and db==storage.DB_PATH: self.present_favorite_chips(items)
        if self._manual_reader is not None and self._manual_reader.submit(Task(db,sources.EXCLUSIONS,lambda:explorer_workspace.load_favorites(path),lambda v:v,done,lambda _:self.status.setText('Favoris indisponibles.'))): polling.set_active(self,True)
