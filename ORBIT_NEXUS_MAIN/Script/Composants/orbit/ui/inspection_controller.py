"""Inspection responsibilities extracted from MainWindow; owner-thread contract unchanged."""
import os
from threading import Event
from orbit.core import storage
from orbit.core import chrome_sync
from orbit.core import explorer_workspace
from orbit.core.manual_reader import Task
from orbit.ui import polling
from pathlib import Path
from datetime import datetime
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox
from PySide6.QtWidgets import QFileDialog
from PySide6.QtWidgets import QInputDialog
from orbit.collectors import sources
from orbit.collectors import details
from orbit.collectors import system_preview
from orbit.collectors import explorer_preview
from orbit.collectors import historical_sources
from orbit.ui.window_common import modal_barrier

class InspectionMixin:
    @modal_barrier
    def import_details(self, category):
        if self._collection_paused:
            QMessageBox.information(self,'Collecte suspendue','Reprenez la collecte avant un import volontaire.')
            return
        if self._worker is None or not self.worker_idle():
            QMessageBox.information(self,'Import indisponible','Une opération est en cours ou le moteur n’est pas disponible. Réessayez.')
            return
        local=os.environ.get('LOCALAPPDATA','')
        roaming=os.environ.get('APPDATA','')
        if category=='web':
            origin=details.CHROME
            domains=()
            precision=chrome_sync.DOMAIN
            if not getattr(self,'_chrome_config_valid',True):
                QMessageBox.warning(self,'Import Chrome bloqué','Réparez les réglages de synchronisation et d’exclusion Chrome avant l’import.')
                return
            config = getattr(self,'_chrome_schedule',None)
            if isinstance(config,chrome_sync.Schedule):
                domains=config.config.domains
                precision=config.config.precision
            prepare=lambda db,path,rules: details.prepare_manual_chrome(db,path,rules,precision=precision)
            commit=lambda db,batch: details.commit_manual_chrome(db,batch,domains=domains)
            hint='Fermez Chrome complètement. Sélectionnez le fichier History de votre propre profil (Default ou Profile N). Jusqu’à 50 000 visites récentes. URL HTTP(S) : '+chrome_sync.PRECISION_LABELS[precision]+'. Les anciennes visites importées restent inchangées.'
            start=str(Path(local)/'Google'/'Chrome'/'User Data'/'Default') if local else ''
            picker=lambda: QFileDialog.getOpenFileName(self,'Fichier History de mon profil Chrome',start,'History (History)')[0]
        elif category=='games':
            origin=details.STEAM
            prepare=lambda db,path,rules: details.prepare_steam(path,rules)
            commit=details.commit_references
            hint='Sélectionnez le dossier steamapps de votre bibliothèque. Seuls les manifestes contenant LastPlayed sont retenus : dernière activité déclarée, sans preuve de l’heure de lancement ni attribution à un compte. Répétez pour vos autres bibliothèques.'
            start=str(Path(os.environ.get('ProgramFiles(x86)',r'C:\Program Files (x86)'))/'Steam'/'steamapps')
            picker=lambda: QFileDialog.getExistingDirectory(self,'Dossier steamapps local',start)
        elif category=='media':
            origin=details.VLC
            prepare=lambda db,path,rules: details.prepare_vlc(path,rules)
            commit=details.commit_references
            hint='Fermez VLC. Sélectionnez votre fichier vlc-qt-interface.ini. Les références aux fichiers médias locaux sont importées, sans date de lecture certaine. Aucun fichier vidéo n’est ouvert.'
            start=str(Path(roaming)/'vlc') if roaming else ''
            picker=lambda: QFileDialog.getOpenFileName(self,'Configuration récente VLC',start,'Configuration VLC (vlc-qt-interface.ini)')[0]
        else:
            return
        if QMessageBox.question(self,'Import local volontaire',hint+'\n\nJe confirme qu’il s’agit de mes données. Les traces seront conservées en clair dans O.R.B.I.T. et ses sauvegardes. Une suppression dans le logiciel source ne supprimera pas les imports. Continuer ?',QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes:
            return
        path=picker()
        if not path or self._collection_paused or not self.worker_idle():
            return
        db=storage.DB_PATH
        rules=sources.EXCLUSIONS
        def complete(result):
            if category in getattr(self,"_hidden_tabs",set()):
                self.refresh_table()
                QMessageBox.information(self,"Import terminé",f"{result.inserted} nouvelles références. Réaffichez l’onglet dans Paramètres pour le consulter.")
                return
            self.set_nav(category)
            for widget in (self.search,self.period,self.source_filter,self.reliability_filter,self.scope_filter):
                widget.blockSignals(True)
            self.search.clear(); self.search_text=''
            self.period.setCurrentIndex(0)
            self.source_filter.setCurrentText(origin)
            self.reliability_filter.setCurrentIndex(0)
            self.scope_filter.setCurrentIndex(2)
            for widget in (self.search,self.period,self.source_filter,self.reliability_filter,self.scope_filter):
                widget.blockSignals(False)
            self.filters_changed()
            extra=' Limite atteinte ; import partiel.' if result.limited else ''
            QMessageBox.information(self,'Import terminé',f'{result.found} éléments examinés ; {result.inserted} nouveaux ; {result.ignored} ignorés ; {result.found-result.inserted-result.ignored} doublons.{extra}')
        def failed(exc):
            # Never log or display source URLs/media paths through raw parser errors.
            msg=str(exc) if type(exc) is ValueError else 'Lecture ou écriture impossible. Vérifiez le format, la fermeture du logiciel et le stockage local.'
            QMessageBox.warning(self,'Import impossible',msg)
        reader=getattr(self,'_manual_reader',None)
        try:
            accepted=reader is not None and reader.submit(Task(db,rules,
                lambda:prepare(db,path,rules),lambda batch:commit(db,batch),complete,failed))
        except Exception:
            accepted=False
        if accepted:
            polling.set_active(self,True)
            self.status.setText('Lecture locale volontaire en cours… Le moteur d’écriture reste disponible.')
        else:
            QMessageBox.information(self,'Import différé','Une lecture est déjà en cours ou le lecteur est indisponible. Relancez l’import.')

    def _explorer_preview(self,title,operation,formatter,*,cancel=None):
        """Voluntary read lane, with existing pause/privacy invalidation."""
        if self._collection_paused or not self.worker_idle():
            QMessageBox.information(self,title,'Lecture indisponible pendant une autre opération ou la pause de collecte.'); return
        def complete(result):
            dialog=QMessageBox(self); dialog.setWindowTitle(title); dialog.setTextFormat(Qt.PlainText)
            dialog.setText('Aperçu local EXPLORER — afficher les détails. Aucun événement ajouté à la base.')
            dialog.setDetailedText(result if cancel is not None else formatter(result)); dialog.setStandardButtons(QMessageBox.Ok); dialog.exec()
            self.status.setText('Aperçu terminé.')
        def failed(exc): QMessageBox.warning(self,title,'Lecture indisponible, source incompatible ou exclue. Aucune donnée ajoutée.')
        reader=getattr(self,'_manual_reader',None)
        # Intelligence has no write step. Prepare the text in the read lane and
        # deliver directly on the owner thread, never queue it behind SQLite writes.
        read=(lambda:formatter(operation())) if cancel is not None else operation
        if reader is not None and reader.submit(Task(storage.DB_PATH,sources.EXCLUSIONS,read,lambda result:result,complete,failed,cancel=cancel,read_only=cancel is not None)):
            polling.set_active(self,True); self.status.setText('Aperçu EXPLORER en cours…')
        else: QMessageBox.information(self,title,'Une lecture est déjà en cours.')

    @modal_barrier
    def explorer_userassist(self):
        if self._collection_paused or not self.worker_idle(): return
        rules=sources.EXCLUSIONS
        if rules.apps or rules.folders:
            QMessageBox.information(self,'UserAssist','Aperçu refusé : exclusions actives.'); return
        if QMessageBox.question(self,'UserAssist — aperçu volontaire',
                'Lire les références d’applications et raccourcis du compte Windows courant (HKCU) ? Aucun import, aucune modification du registre, aucun accès aux cibles.',
                QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes: return
        self._explorer_preview('UserAssist — métadonnées déclarées',lambda:historical_sources.userassist(rules),historical_sources.preview_text)

    @modal_barrier
    def explorer_jump_list(self):
        if self._collection_paused or not self.worker_idle(): return
        rules=sources.EXCLUSIONS
        if rules.apps or rules.folders:
            QMessageBox.information(self,'Jump List','Aperçu refusé : exclusions actives.'); return
        if QMessageBox.question(self,'Jump List — aperçu volontaire',
                'Choisissez une copie locale de votre propre fichier AutomaticDestinations-ms, pas le fichier actif du profil. Seuls les chemins locaux déclarés dans DestList sont affichés, sans import ni accès aux cibles. Continuer ?',
                QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes: return
        path,_=QFileDialog.getOpenFileName(self,'Choisir une copie personnelle','','Jump Lists (*.automaticDestinations-ms)')
        if not path: return
        self._explorer_preview('Jump List — métadonnées déclarées',lambda:historical_sources.jump_list(path,rules),historical_sources.preview_text)

    @modal_barrier
    def explorer_folder(self):
        path=QFileDialog.getExistingDirectory(self,'Choisir un dossier local personnel (aperçu non récursif)')
        if not path: return
        rules=sources.EXCLUSIONS
        self._explorer_preview('Explorateur — métadonnées',lambda:explorer_preview.folder_preview(path,rules),explorer_preview.folder_text)

    @modal_barrier
    def explorer_browser(self,browser,persist=False):
        if not getattr(self,'_chrome_config_valid',True):
            QMessageBox.warning(self,browser,'Réglages de confidentialité indisponibles.'); return
        if self._collection_paused or not self.worker_idle(): return
        hint='Choisissez une copie personnelle cohérente du fichier d’historique, réalisée navigateur fermé. Aucun fichier de profil actif ni journal SQLite.'
        if persist:
            hint+=' Import volontaire de 2 000 visites au maximum, hôtes HTTP(S) seuls et dates en clair dans ORBIT et ses sauvegardes. Les domaines exclus dans les réglages Chrome sont aussi appliqués. L’oubli d’un domaine Chrome ne vise que Chrome. La suppression dans le navigateur ne supprime pas les imports. Les exclusions de dossiers empêchent cet import.'
        else: hint+=' Seuls des comptes par jour seront affichés, sans URL ni import.'
        if QMessageBox.question(self,browser+' — copie hors ligne',hint,QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes: return
        path,_=QFileDialog.getOpenFileName(self,'Choisir une copie hors ligne','','Tous les fichiers (*)')
        if not path: return
        rules=sources.EXCLUSIONS
        schedule=getattr(self,'_chrome_schedule',None)
        domains=tuple(schedule.config.domains) if schedule is not None else ()
        if not persist:
            self._explorer_preview(browser+' — aperçu',lambda:explorer_preview.browser_preview(path,browser,rules,domains=domains),explorer_preview.browser_text)
            return
        if self._collection_paused or not self.worker_idle() or rules.folders: 
            QMessageBox.information(self,browser,'Import indisponible ou exclusions de dossiers actives.'); return
        db=storage.DB_PATH
        config=schedule.config if schedule is not None else None
        def commit(batch):
            # Domain settings can change while the voluntary reader is busy.
            current=getattr(self,'_chrome_schedule',None)
            if not getattr(self,'_chrome_config_valid',True) or (current.config if current is not None else None)!=config:
                raise ValueError('Réglages modifiés ; relancer l’import.')
            return details.commit_references(db,batch)
        def complete(result):
            self.refresh_table()
            QMessageBox.information(self,browser,f'{result.found} examinés ; {result.inserted} nouveaux ; {result.ignored} ignorés ; {result.found-result.inserted-result.ignored} doublons.'+(' Import partiel.' if result.limited else ''))
        def failed(exc): QMessageBox.warning(self,browser,'Import impossible ; source incohérente, exclue ou indisponible.')
        reader=getattr(self,'_manual_reader',None)
        if reader is not None and reader.submit(Task(db,rules,lambda:explorer_preview.prepare_browser_import(path,browser,rules,domains=domains),commit,complete,failed)):
            polling.set_active(self,True); self.status.setText('Import navigateur volontaire en cours…')
        else: QMessageBox.information(self,browser,'Une lecture est déjà en cours.')

    @modal_barrier
    def explorer_hardware(self):
        path=QFileDialog.getExistingDirectory(self,'Choisir le volume local à mesurer')
        if not path: return
        rules=sources.EXCLUSIONS
        def read():
            if rules.excludes(path): raise ValueError('Volume exclu.')
            return explorer_preview.hardware_preview(path or None)
        self._explorer_preview('Matériel — instantané',read,explorer_preview.hardware_text)

    @modal_barrier
    def intelligence_workspace(self, export=False):
        from orbit.core import intelligence, ENGINE_VERSION
        if self._collection_paused or not self.worker_idle(): return
        raw,ok=QInputDialog.getText(self,f'Analyse locale — ENGINE {ENGINE_VERSION}',
            'Catégorie et période : fichiers hier, jeux en octobre 2026, tout 7 jours, web 2025, système 2026-12-01 au 2026-12-08. Filtre facultatif : web 7 jours source chrome.',text='tout 7 jours')
        if not ok: return
        try: req=intelligence.parse(raw)
        except ValueError as exc:
            QMessageBox.warning(self,'Recherche guidée',str(exc)); return
        db=storage.DB_PATH; rules=sources.EXCLUSIONS
        if not export:
            cancel=Event()
            self._explorer_preview(f'ENGINE {ENGINE_VERSION} — aperçu local',lambda:intelligence.investigate(db,req,rules=rules,cancelled=cancel.is_set),intelligence.text,cancel=cancel.set)
            return
        if QMessageBox.question(self,'Exporter le rapport local','Exporter les dates et nombres de traces par jour/source/classe/nature de date, sans chemins, domaines, noms, notes ni identifiants ? Ces statistiques peuvent être personnelles.',QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes: return
        path,_=QFileDialog.getSaveFileName(self,'Rapport INTELLIGENCE','orbit-analyse.json','JSON (*.json)')
        if not path or db!=storage.DB_PATH or rules!=sources.EXCLUSIONS or self._collection_paused or not self.worker_idle(): return
        self.submit_maintenance('Rapport INTELLIGENCE',lambda:intelligence.export_report(db,path,req,rules=rules),
            lambda n:self.notify_annex(f'Rapport exporté : {n} traces dans la sélection.'),
            lambda _:QMessageBox.warning(self,'Rapport indisponible','Analyse interrompue ou destination inaccessible.'))

    @modal_barrier
    def explorer_day(self,archive=False):
        from datetime import date
        db=storage.DB_PATH
        if archive:
            db,_=QFileDialog.getOpenFileName(self,'Choisir une archive EXPLORER personnelle','','Base SQLite (*.db)')
            if not db: return
        raw,ok=QInputDialog.getText(self,'Reconstruction d’une journée','Date locale (AAAA-MM-JJ) :',text=date.today().isoformat())
        if not ok: return
        try: day=date.fromisoformat(raw)
        except ValueError:
            QMessageBox.warning(self,'Date invalide','Utilisez AAAA-MM-JJ.'); return
        rules=sources.EXCLUSIONS
        def read():
            if archive:
                db_path=details.checked_local(db)
                if rules.excludes(str(db_path),db_path.name): raise ValueError('Archive exclue.')
                details._check_sidecars(db_path)
            else: db_path=db
            return explorer_workspace.day_report(db_path,day,archive=archive)
        self._explorer_preview('Reconstruction de la journée',read,explorer_workspace.day_text)

    @modal_barrier
    def explorer_compare_days(self):
        from datetime import date, timedelta
        if self._collection_paused or not self.worker_idle(): return
        today=date.today()
        days=[]
        for label,default in (('Première journée',today-timedelta(days=1)),('Seconde journée',today)):
            raw,ok=QInputDialog.getText(self,'Comparer deux journées',label+' (AAAA-MM-JJ) :',text=default.isoformat())
            if not ok: return
            try:
                day=date.fromisoformat(raw)
                if day==date.max or day in days: raise ValueError('Date invalide.')
            except ValueError:
                QMessageBox.warning(self,'Date invalide','Choisissez deux dates distinctes au format AAAA-MM-JJ.'); return
            days.append(day)
        db=storage.DB_PATH
        self._explorer_preview('Comparer deux journées',lambda:explorer_workspace.compare_days(db,*days),explorer_workspace.comparison_text)

    @modal_barrier
    def explorer_archive(self):
        if QMessageBox.question(self,'Archive EXPLORER','Créer une copie indépendante de toute la base, avec les chemins et données personnelles en clair. L’original ne sera pas modifié ; aucune rotation ou suppression automatique. Continuer ?',QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes: return
        path,_=QFileDialog.getSaveFileName(self,'Créer une archive EXPLORER',str(Path.home()/datetime.now().strftime('ORBIT-EXPLORER-%Y%m%d-%H%M%S.db')),'Base SQLite (*.db)')
        if not path or not self.worker_idle(): return
        db=storage.DB_PATH
        def operation():
            self.collector.usage.flush()
            return explorer_workspace.create_snapshot(db,path)
        def complete(result):
            self.notify_annex(f'Archive créée : {result[0]} traces et {result[1]} intervalles copiés et vérifiés. Base active inchangée.')
        self.submit_maintenance('Archive EXPLORER',operation,complete,lambda exc:QMessageBox.warning(self,'Archive impossible','La copie, si créée, est incomplète ; ne pas l’utiliser.'))

    @modal_barrier
    def explorer_favorite(self,action):
        path=storage.DATA_DIR/'explorer-searches.json'
        try:
            if action=='save':
                term=self.search.text().strip()
                if not term: QMessageBox.information(self,'Recherche','Saisissez une recherche avant de l’enregistrer.'); return
                if QMessageBox.question(self,'Recherche enregistrée','Mémoriser ce texte en clair sur ce PC ? Les recherches sont séparées de l’historique et doivent être supprimées séparément.',QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes: return
                self.submit_maintenance('Recherche enregistrée',lambda:explorer_workspace.save_favorite(path,term),lambda items:self.present_favorite_chips(items),lambda _:QMessageBox.warning(self,'Recherche','Enregistrement impossible.'))
                return
            # Small bounded local configuration, no database mutation.
            items=explorer_workspace.load_favorites(path)
            if not items: QMessageBox.information(self,'Recherche','Aucune recherche enregistrée.'); return
            term,ok=QInputDialog.getItem(self,'Recherches enregistrées','Choisir une recherche (texte uniquement) :',items,0,False)
            if not ok: return
            if action=='open': self.search.setText(term)
            else: self.submit_maintenance('Suppression recherche',lambda:explorer_workspace.save_favorite(path,term,remove=True),lambda items:self.present_favorite_chips(items),lambda _:QMessageBox.warning(self,'Recherche','Suppression impossible.'))
        except (ValueError,OSError): QMessageBox.warning(self,'Recherche','Configuration indisponible ou invalide.')

    @modal_barrier
    def import_system_events(self):
        if self._collection_paused or not self.worker_idle():
            QMessageBox.information(self,'Import System','Lecture indisponible pendant une autre opération ou la pause.'); return
        rules=sources.EXCLUSIONS
        if rules.apps or rules.folders:
            QMessageBox.information(self,'Import System','Des exclusions sont actives : import refusé, aperçu uniquement.'); return
        if QMessageBox.question(self,'Import System volontaire',
            'Importer jusqu’à 200 signaux du journal System de votre PC dans l’historique local et ses sauvegardes. Aucun compte, chemin, message brut ou contenu enregistré. Les dates sont celles de journalisation, sans cause déduite. Les traces supprimées peuvent être réimportées manuellement. Continuer ?',
            QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes: return
        if self._collection_paused or not self.worker_idle() or rules!=sources.EXCLUSIONS: return
        db=storage.DB_PATH
        def complete(result):
            self.refresh_table()
            QMessageBox.information(self,'Import System terminé',f'{result.found} examinés ; {result.inserted} nouveaux ; {result.ignored} ignorés ; {result.found-result.inserted-result.ignored} doublons.'+(' Limite atteinte ; import partiel.' if result.limited else ''))
        def failed(exc):
            QMessageBox.warning(self,'Import System impossible','Journal ou stockage indisponible. Aucune modification de sécurité effectuée.')
        reader=getattr(self,'_manual_reader',None)
        if reader is not None and reader.submit(Task(db,rules,lambda:system_preview.prepare_local_import(rules),lambda batch:details.commit_references(db,batch),complete,failed)):
            polling.set_active(self,True); self.status.setText('Lecture System volontaire en cours…')
        else: QMessageBox.information(self,'Import différé','Une lecture est déjà en cours.')

    @modal_barrier
    def show_system_preview(self, from_file=False):
        if self._collection_paused or not self.worker_idle():
            QMessageBox.information(self,'Aperçu indisponible','Reprenez la collecte ou attendez la fin de l’opération en cours.'); return
        if QMessageBox.question(self,'Aperçu système volontaire',
            'Lire jusqu’à 30 événements récents du canal System (démarrage, arrêt, veille, mises à jour et autres signaux sélectionnés) de votre propre PC ou journal EVTX. Aperçu local uniquement ; aucun message brut, compte, chemin ou événement ne sera ajouté à l’historique. Continuer ?',
            QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes: return
        path=None
        if from_file:
            path,_=QFileDialog.getOpenFileName(self,'Choisir mon journal EVTX local','','Journal Windows (*.evtx)')
            if not path: return
        if self._collection_paused or not self.worker_idle(): return
        def complete(result):
            dialog=QMessageBox(self); dialog.setWindowTitle('Aperçu du journal système (expérimental)')
            dialog.setTextFormat(Qt.PlainText)
            dialog.setText(f'{len(result.records)} signaux affichables sur {result.scanned} examinés, {result.rejected} ignorés. '+('Limite atteinte ; aperçu partiel. ' if result.limited else '')+'Aucun enregistrement dans ORBIT. La rétention du journal peut limiter l’historique.')
            dialog.setDetailedText(system_preview.preview_text(result)); dialog.setStandardButtons(QMessageBox.Ok); dialog.exec()
            self.status.setText('Aperçu système terminé.')
        def failed(exc):
            QMessageBox.warning(self,'Aperçu impossible','Journal indisponible, accès refusé ou format non pris en charge. Aucun changement de sécurité effectué.')
        reader=getattr(self,'_manual_reader',None)
        # Reuse the guarded manual read lane. Identity acknowledgement on the
        # writer has no database access or mutation; stale previews are dropped.
        if reader is not None and reader.submit(Task(storage.DB_PATH,sources.EXCLUSIONS,
                lambda:system_preview.read_preview(path),lambda result:result,complete,failed)):
            polling.set_active(self,True); self.status.setText('Aperçu système en cours…')
        else: QMessageBox.information(self,'Aperçu différé','Une lecture est déjà en cours.')

    def poll_manual_import(self):
        reader=self._manual_reader
        def valid(task):
            return (task.db==storage.DB_PATH and task.rules==sources.EXCLUSIONS
                and not self._collection_paused and not self._quitting and not self._session_ending
                and not self._pending_stop)
        def admit(task,batch):
            def write():
                try: return task.commit(batch)
                except Exception: raise RuntimeError('Écriture de l’import impossible.') from None
            def notify(callback):
                def deliver(value):
                    if not self._quitting and not self._session_ending: callback(value)
                return deliver
            return self.submit_job('écriture import volontaire',write,notify(task.done),notify(task.failed))
        reader.poll(valid,admit)
        if reader.slow_notice():
            self.status.setText("Import volontaire : lecture lente ou bloquée ; reprise limitée à un lecteur de secours.")
