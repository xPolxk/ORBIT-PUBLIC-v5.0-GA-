"""Collection responsibilities extracted from MainWindow; owner-thread contract unchanged."""
from orbit.core.db import connection
from orbit.core import storage
from orbit.core import chrome_sync
from orbit.core import explorer
from orbit.core.controller import Command
from orbit.core.worker import WorkerInitializationError
from orbit.ui import polling
from orbit.ui.workspace import WorkspaceMixin
import time
from datetime import datetime
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from PySide6.QtWidgets import QMessageBox
from PySide6.QtWidgets import QSystemTrayIcon
from PySide6.QtWidgets import QInputDialog
from orbit.collectors import sources
from orbit.collectors import details
from orbit.ui.annex_view import AnnexMixin
from orbit.ui.window_common import modal_barrier, open_path

class CollectionMixin:
    def submit_job(self, name, fn, callback, on_error=None):
        if getattr(self,'_modal_barrier',False) or self._worker is None or not self._worker.submit(name, fn):
            return False
        self._job_callback, self._job_error = callback, on_error
        polling.set_active(self,True)
        return True

    def submit_maintenance(self, name, operation, complete, failed):
        """Explicit, already-confirmed user action; no new writer or job backlog.

        May admit the confirmed operation inside its modal barrier. Timers still
        use submit_job and cannot bypass that barrier. Only the worker executes
        I/O; callbacks run on the GUI owner thread after polling.
        """
        if not self.worker_idle() or getattr(self,'_session_ending',False):
            return False
        worker=self._worker
        if worker is None:
            self.status.setText('Moteur indisponible ; aucune opération lancée.')
            return False
        def notify(callback):
            def deliver(value):
                if not self._quitting and not getattr(self,'_session_ending',False):
                    callback(value)
            return deliver
        def run():
            # The observation lane is shared with this maintenance task. Never
            # infer a continuous foreground duration across the interruption.
            self.collector.handle(Command.INTERRUPT)
            return operation()
        try:
            accepted=worker.submit(name,run)
        except Exception as exc:
            failed(exc)
            return False
        if not accepted:
            self.status.setText('Moteur occupé ; aucune opération lancée.')
            return False
        self._maintenance_active=True
        self._job_callback,self._job_error=notify(complete),notify(failed)
        polling.set_active(self,True)
        self.status.setText(name+' en cours… Journal temporairement différé.')
        return True

    def refresh_after_maintenance(self):
        self.refresh_table()
        page=getattr(self,'analytics_pages',{}).get(self.current_view)
        if page is not None:
            page.refresh()

    def process_worker(self):
        try:
            CollectionMixin._process_worker_cycle(self)
        finally:
            polling.settle(self,polling.pending(self))

    def _process_worker_cycle(self):
        if getattr(self, '_writer_finalizing', False):
            CollectionMixin.poll_writer_finalization(self)
            return
        if getattr(self,'_export_worker',None) is not None:
            self.process_parallel_export()
        if getattr(getattr(self, "_history_reader", None), "busy", False):
            self.process_history_reader()
        if getattr(getattr(self,"_analytics_reader",None),"busy",False):
            self.process_analytics_reader()
        if getattr(getattr(self,"_process_reader",None),"busy",False) and not getattr(self,"_modal_barrier",False):
            self.poll_process_snapshot()
        worker = self._worker
        if worker is None:
            return
        result = worker.poll() if worker.busy else None
        if self._export_cancel is not None:
            self.export_button.setText(f"Annuler export ({self._export_progress})")
        if result is not None:
            callback, on_error = self._job_callback, self._job_error
            self._job_callback = self._job_error = None
            self._maintenance_active=False
            try:
                if result.error is not None:
                    if on_error:
                        on_error(result.error)
                    else:
                        self.status.setText(f"Tâche {result.name} impossible : {result.error}")
                elif callback:
                    callback(result.value)
            except Exception:
                sources.logger.exception('Traitement du résultat du worker impossible')
        if (self._worker is None or self._worker.busy or getattr(self,'_modal_barrier',False)
                or getattr(self, '_writer_finalizing', False)):
            return
        if self._pending_stop:
            self._pending_stop = False
            user = self._pending_user_stop
            self._pending_user_stop = False
            self.stop_live(user=user)
        elif self._pending_scan is not None and not self._quitting:
            kind = self._pending_scan
            self._pending_scan = None
            self.request_scan(kind)
        elif getattr(getattr(self,"_manual_reader",None),"busy",False):
            self.poll_manual_import()
            # A stalled voluntary read must not starve automatic Chrome.
            if self._worker is not None and not self._worker.busy and getattr(self,"_chrome_request",None) is not None:
                self.process_chrome_reader()
        elif isinstance(getattr(self,"_chrome_schedule",None),chrome_sync.Schedule):
            if getattr(self,'_chrome_request',None) is not None:
                self.process_chrome_reader()
            # The independent one-second timer owns ordinary scheduling.
            # Only retry immediately after a writer completion.
            if result is not None:
                self.maybe_sync_chrome()

    def worker_idle(self):
        if self._quitting or getattr(self,"_export_cancel",None) is not None or (self._worker is not None and (self._worker.busy or self._pending_stop)):
            self.status.setText("Une opération est en cours ; réessayez lorsque la collecte est disponible.")
            return False
        return True

    def request_scan(self, kind):
        if self._quitting or self._collection_paused:
            return
        fn = self.collector.scan_one if kind == 'recent' else self.collector.scan_all
        action = (lambda: fn(sources.scan_recent_lnk)) if kind == 'recent' else fn
        def complete(added):
            if kind == 'manual':
                self.refresh_table()
            elif added or kind == 'all':
                self.refresh_automatic()
            self.update_scan_status(added)
        if not self.submit_job('scan', action, complete):
            priority = {None:0,'recent':1,'all':2,'manual':3}
            if priority[kind] >= priority[self._pending_scan]:
                self._pending_scan = kind

    def finish_worker_stop(self, _value):
        self.sync_live_status()
        if self._quit_after_worker and self._worker is not None:
            self._writer_finalizing = True
            self.status.setText('Fermeture du moteur en cours…')
            CollectionMixin.poll_writer_finalization(self)

    def poll_writer_finalization(self):
        # Never wait for native COM finalization on the GUI thread.
        # Keep the writer reference and poll until its thread actually exits.
        if not self._worker.close(timeout=0):
            return
        self._writer_finalizing = False
        self._worker = None
        self._quit_after_worker = False
        self._writer_shutdown_confirmed = True
        self.worker_timer.stop()
        self.close()

    def worker_stop_failed(self, error):
        if isinstance(error, WorkerInitializationError) and self._quit_after_worker:
            # No job could have executed if COM initialization failed.
            self.finish_worker_stop(None)
            return
        self.sync_live_status()
        was_quitting=self._quit_after_worker
        self._quit_after_worker=False
        self._quitting=self._session_ending
        self.status.setText(f"Arrêt suspendu : durées non enregistrées. {error}")
        if self._session_ending:
            return
        if was_quitting and QMessageBox.question(self,'Durées en attente',
                'Impossible d’écrire le tampon. Quitter malgré tout et abandonner uniquement les durées encore en mémoire ? Les traces déjà enregistrées ne sont pas supprimées.',
                QMessageBox.Yes|QMessageBox.No,QMessageBox.No)==QMessageBox.Yes and self.worker_idle():
            # Explicitly confirmed discard, only the volatile measurement buffer.
            self.collector.usage.clear()
            self._quitting=True
            self._quit_after_worker=True
            self.finish_worker_stop(None)
            return
        QMessageBox.warning(self, "Enregistrement impossible", "Les durées restent en mémoire. Vérifiez le disque, puis réessayez de quitter.")

    def update_scan_status(self, count):
        reports = list(sources.LAST_REPORTS.values())
        found = sum(r.found for r in reports)
        errors = sum(r.errors for r in reports)
        if self.view_paused:
            return
        self.status.setText(f"Derniers scans par source : {found} références détectées, {errors} erreurs. Cette collecte : {count} nouvelles. Voir Diagnostics.")

    def show_diagnostics(self):
        db=storage.DB_PATH
        def read():
            from orbit.core.com_lane import health_text
            return sources.diagnostic_text(db)+"\n\nJournal en direct : "+("actif" if self.collector.enabled else "arrêté")+"\n"+health_text()
        def complete(text):
            dialog = QMessageBox(self)
            dialog.setWindowTitle("Diagnostics de collecte — pourquoi aucune trace ?")
            dialog.setTextFormat(Qt.PlainText)
            dialog.setText(text)
            dialog.setStandardButtons(QMessageBox.Ok)
            recent_button = dialog.addButton("Ouvrir le dossier Recent", QMessageBox.ActionRole)
            copy_button = dialog.addButton("Copier le diagnostic", QMessageBox.ActionRole)
            dialog.exec()
            if dialog.clickedButton() == recent_button:
                open_path(str(sources.recent_directory()))
            elif dialog.clickedButton() == copy_button:
                QApplication.clipboard().setText(dialog.text())
            self.status.setText('Diagnostic terminé.')
        self.submit_maintenance('Diagnostic',read,complete,
            lambda exc: QMessageBox.warning(self,'Diagnostic impossible',str(exc)))

    def show_coverage(self):
        filters=getattr(self,'_displayed_filters',None)
        if filters is None:
            QMessageBox.warning(self,'Couverture indisponible','Attendez une vue filtrée valide.'); return
        db=storage.DB_PATH; now=self._view_as_of
        def complete(report):
            dialog=QMessageBox(self); dialog.setWindowTitle('Couverture des traces filtrées')
            dialog.setTextFormat(Qt.PlainText); dialog.setText(explorer.coverage_text(report))
            dialog.setStandardButtons(QMessageBox.Ok); dialog.exec()
            self.status.setText('Diagnostic de couverture terminé.')
        self.submit_maintenance('Couverture',lambda:explorer.coverage(db,filters,datetime.fromtimestamp(now).date(),now=now),complete,
            lambda exc:QMessageBox.warning(self,'Couverture indisponible',str(exc)))

    def sync_live_status(self):
        label = "Arrêter le journal" if self.collector.enabled else "Démarrer le journal"
        state = ("ERREUR TEMPORAIRE" if self.collector.error else "EN DIRECT") if self.collector.enabled else ("ERREUR" if self.collector.error else "EN PAUSE")
        if self.collector.enabled and self.collector.unavailable and not self.collector.error:
            state = "OBSERVATION INDISPONIBLE"
        if self.collector.enabled and getattr(self.collector, "session_blocked", False):
            state = "SESSION NON OBSERVABLE"
        if getattr(self,'_collection_paused',False):
            state = "PAUSE EN COURS" if self._worker is not None and (self._worker.busy or self._pending_stop) else "PAUSE COLLECTE"
        self.live_button.setText(label)
        if isinstance(self,AnnexMixin):
            if self.collector.enabled:
                if self._annex_journal_started is None: self._annex_journal_started=time.monotonic()
                elapsed=int(max(0,time.monotonic()-self._annex_journal_started))//60
                self.stat_sources[1].setToolTip(f'Journal démarré depuis {elapsed//60} h {elapsed%60:02d} min ; ce n’est pas une durée d’activité.')
            else:
                self._annex_journal_started=None; self.stat_sources[1].setToolTip('Journal arrêté.')
        self.stat_sources[1].setText(state)
        if hasattr(self,'collection_pause_button'):
            self.collection_pause_button.setText('Reprendre les références' if self._collection_paused else 'Suspendre la collecte')
        if self.tray is not None:
            self.tray_live_action.setText(label)
            if hasattr(self,'tray_pause_action'):
                self.tray_pause_action.setText('Reprendre les références' if self._collection_paused else 'Suspendre la collecte')
            chrome = getattr(self, "_chrome_schedule", None)
            extra = (f" · Chrome : {chrome_sync.LABELS[chrome.config.mode]}" if isinstance(chrome, chrome_sync.Schedule) else "")
            self.tray.setToolTip(f"O.R.B.I.T. — Journal : {state}{extra}")

    def stop_live(self, *, user=False):
        self.live_timer.stop()
        manual=getattr(self,"_manual_reader",None)
        if manual is not None: manual.invalidate()
        if getattr(self,"_reference_reader",None) is not None: self.invalidate_reference_reads()
        schedule=getattr(self,"_chrome_schedule",None)
        if user and isinstance(schedule,chrome_sync.Schedule) and schedule.config.mode==chrome_sync.AUTOMATIC and getattr(self,"_chrome_cache",None) is not None:
            # Even a quick stop/restart must not admit an older prepared read.
            self._chrome_cache=details.ChromeCache()
        if getattr(self, '_worker', None) is not None:
            self._pending_scan = None if self._quitting else self._pending_scan
            if self._worker.busy or getattr(self,'_modal_barrier',False):
                self._pending_stop = True
                self._pending_user_stop = self._pending_user_stop or user
                self.status.setText('Arrêt du journal en cours…')
                return None
            def stop():
                self.collector.handle(Command.USER_STOP if user else Command.STOP)
                self.collector.usage.flush()
            self.submit_job('arrêt', stop, self.finish_worker_stop, self.worker_stop_failed)
            self.status.setText('Arrêt du journal en cours…')
            return None
        self.collector.handle(Command.USER_STOP if user else Command.STOP)
        self.sync_live_status()
        try:
            self.collector.usage.flush()
        except Exception:
            sources.logger.exception("Vidage des durées impossible")
            self.status.setText("Journal arrêté ; durées en attente, nouvelle tentative avant sauvegarde ou sortie.")
            return False
        return True

    def quit_application(self):
        self._quitting = True
        if getattr(self,"_export_cancel",None) is not None:
            self._export_cancel.set()
        self.close()

    def session_ending(self, _manager):
        self._session_ending = True
        self._quitting = True
        if getattr(self,"_export_cancel",None) is not None:
            self._export_cancel.set()
        if not getattr(self, '_writer_finalizing', False):
            self.stop_live()
        if self._worker is not None:
            deadline = time.monotonic() + 2.0
            while self._worker is not None and self._worker.busy and time.monotonic() < deadline:
                self.process_worker()
                time.sleep(.02)
            if self._worker is not None and self._worker.busy:
                sources.logger.warning('Fin de session : le worker n’a pas confirmé le vidage dans le délai.')

    def handle_close_event(self, event):
        if getattr(self, '_writer_finalizing', False) and not getattr(self, '_session_ending', False):
            event.ignore()
            return
        self.save_preferences()
        if (not self._quitting and not getattr(self,"_session_ending",False) and self.close_to_tray and self.tray is not None
                and QSystemTrayIcon.isSystemTrayAvailable() and self.tray.isVisible()):
            event.ignore()
            self.hide()
            if not self._tray_notice_shown:
                self._tray_notice_shown = True
                state = "Journal en direct actif." if self.collector.enabled else "Journal en pause."
                self.tray.showMessage("O.R.B.I.T. reste ouvert", state + " Clic droit sur l’icône pour quitter.", QSystemTrayIcon.MessageIcon.Information, 4000)
            return
        self._quitting = True
        if getattr(self,"_export_cancel",None) is not None:
            self._export_cancel.set()
        export_worker=getattr(self,'_export_worker',None)
        if export_worker is not None and not getattr(self,'_session_ending',False):
            # Keep polling until the export acknowledges cancellation and closes
            # its file. Do not stop the writer timer before that acknowledgement.
            self.live_timer.stop()
            event.ignore()
            return
        if export_worker is not None:
            sources.logger.warning('Fin de session : nettoyage de l’export non confirmé.')
        if getattr(self, '_worker', None) is not None and not getattr(self, '_session_ending', False):
            self._quit_after_worker = True
            self.stop_live()
            event.ignore()
            return
        if getattr(self, '_worker', None) is not None and self._session_ending:
            # Windows may terminate the process; do not block shutdown indefinitely.
            self.live_timer.stop()
            self.worker_timer.stop()
            if not self._worker.busy:
                self._worker.close(timeout=.2)
        elif not getattr(self, '_writer_shutdown_confirmed', False) and self.stop_live() is False and not getattr(self, "_session_ending", False):
            self._quitting = False
            event.ignore()
            QMessageBox.warning(self, "Sortie suspendue", "Des durées restent en mémoire. Vérifiez le disque et réessayez de quitter.")
            return
        CollectionMixin.close_readers(self)
        if hasattr(self, "tray_timer"):
            self.tray_timer.stop()
        self.safety_timer.stop()
        self.view_timer.stop()
        self.watcher.blockSignals(True)
        if hasattr(self, "scan_debounce"):
            self.scan_debounce.stop()
        self.search_timer.stop()
        if hasattr(self, "chrome_timer"):
            self.chrome_timer.stop()
        if hasattr(self, "vlc_timer"):
            self.vlc_timer.stop()
        if self.tray is not None:
            self.tray.hide()
        event.accept()
        QApplication.quit()

    def close_readers(self, timeout=.2):
        # Shared budget for every reader, including both reference lanes.
        deadline = time.monotonic() + max(0, timeout)
        def remaining():
            return max(0, deadline-time.monotonic())
        analytics_reader=getattr(self,'_analytics_reader',None)
        if analytics_reader is not None:
            analytics_reader.close(timeout=remaining())
            self._analytics_reader=None
        history_reader=getattr(self,'_history_reader',None)
        if history_reader is not None:
            history_reader.close(timeout=remaining())
            self._history_reader=None
        reader=getattr(self,'_chrome_reader',None)
        if reader is not None:
            # Read-only lane: abandonment cannot write to our database.
            if not reader.close(timeout=remaining()):
                sources.logger.warning('Lecture Chrome non terminée à la sortie ; une copie temporaire peut subsister.')
            self._chrome_reader=None
            self._chrome_request=self._chrome_prepared=None
        manual=getattr(self,"_manual_reader",None)
        if manual is not None:
            manual.close(timeout=remaining())
            self._manual_reader=None
        reference_reader=getattr(self,"_reference_reader",None)
        if reference_reader is not None:
            reference_reader.close(timeout=remaining())
            self._reference_reader=None
        process_reader=getattr(self,"_process_reader",None)
        if process_reader is not None:
            process_reader.close(timeout=remaining())  # No persistent writes in this lane.
            self._process_reader=None
            self._process_request=None

    def toggle_collection_pause(self):
        if not self._collection_paused:
            self._collection_paused = True
            if getattr(self,"_process_reader",None) is not None:
                self.invalidate_process_snapshot()
            if getattr(self,"_chrome_cache",None) is not None:
                self._chrome_cache=details.ChromeCache()
                reader=getattr(self,"_chrome_reader",None)
                if reader is not None and (reader.busy or self._chrome_prepared is not None):
                    self._chrome_schedule.discarded()
            self._pending_scan = None
            self.safety_timer.stop()
            self.scan_debounce.stop()
            self.stop_live(user=True)
            self.sync_live_status()
            self.status.setText('Collecte suspendue : aucune nouvelle demande ; une opération déjà en cours peut se terminer.')
        elif self.worker_idle():
            self._collection_paused = False
            self.safety_timer.start(90_000)
            self.sync_live_status()
            self.status.setText('Références réactivées. Le journal reste arrêté jusqu’à ton consentement.')

    @modal_barrier
    def edit_exclusions(self):
        self.submit_maintenance('Lecture des exclusions',storage.read_privacy_rules,
            self.confirm_exclusions,lambda exc: QMessageBox.warning(self,'Exclusions impossibles',str(exc)))

    @modal_barrier
    def confirm_exclusions(self,current):
        text, ok = QInputDialog.getMultiLineText(self, 'Exclusions locales',
            'Une règle par ligne : app:nom.exe ou dossier:C:\\Chemin.\n'
            'Les références sans chemin sont ignorées si un dossier est exclu. '
            'Les règles ne suppriment pas les anciennes traces et ne couvrent pas les fichiers dont le logiciel d’origine est inconnu.', current)
        if not ok: return
        def operation():
            self.collector.usage.flush()
            storage.save_privacy_rules(text)
            self.collector.session=self.collector.session_factory()
        if getattr(self,'_chrome_cache',None) is not None:
            self._chrome_cache=details.ChromeCache()
        if getattr(self,'_process_reader',None) is not None:
            self.invalidate_process_snapshot()
        self.submit_maintenance('Enregistrement des exclusions',operation,
            lambda _: self.status.setText('Exclusions enregistrées pour les prochaines collectes.'),
            lambda exc: QMessageBox.warning(self,'Exclusions impossibles',str(exc)))

    @modal_barrier
    def edit_idle(self):
        value,ok=QInputDialog.getInt(self,'Mesure des durées','Ignorer les intervalles après N minutes sans entrée Windows (0 = désactivé). Seul le délai est lu, jamais la saisie.',self._idle_minutes,0,60,1)
        if not ok: return
        def operation():
            self.collector.usage.flush()
            storage.save_idle_minutes(value)
        def complete(_):
            self._idle_minutes=value
            self.status.setText(f'Seuil des prochaines mesures : {value} min.' if value else 'Filtre d’inactivité désactivé.')
        self.submit_maintenance('Réglage de l’inactivité',operation,complete,
            lambda exc: QMessageBox.warning(self,'Réglage impossible',str(exc)))

    @modal_barrier
    def edit_wal(self):
        db=storage.DB_PATH
        def read():
            with connection(db,readonly=True,timeout=2) as con:
                return con.execute('PRAGMA journal_mode').fetchone()[0]
        self.submit_maintenance('Lecture du mode SQLite',read,lambda old:self.confirm_wal(db,old),
            lambda exc: QMessageBox.warning(self,'Mode SQLite indisponible',str(exc)))

    @modal_barrier
    def confirm_wal(self,db,old):
        if db!=storage.DB_PATH: return
        mode,ok=QInputDialog.getItem(self,'Mode SQLite expérimental','WAL : uniquement base locale par défaut ; exige un test Windows. Quitter ORBIT avant de copier la base.', ['delete','wal'], int(old=='wal'), False)
        if not ok or mode not in ('wal','delete'): return
        def operation():
            self.collector.usage.flush()
            return storage.configure_wal(db,mode=='wal')
        self.submit_maintenance('Changement du mode SQLite',operation,
            lambda result:self.status.setText('Mode SQLite : '+result.upper()),
            lambda exc: QMessageBox.warning(self,'Mode SQLite non confirmé',str(exc)))

    @modal_barrier
    def redact_chrome(self):
        if QMessageBox.question(self,'Réduire les anciennes URL','Remplacer les anciens chemins Chrome par leur hôte seul ? Les dates, archives et identifiants sont conservés. Les anciennes sauvegardes ne sont pas modifiées.',QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes:
            return
        db=storage.DB_PATH
        def complete(count):
            self.refresh_table()
            self.status.setText(f'{count} anciennes URL réduites.')
        self.submit_maintenance('Réduction des URL',lambda: storage.redact_chrome_history(db),complete,
            lambda _: QMessageBox.warning(self,'Réduction impossible','Les données n’ont pas été modifiées par cette transaction.'))

    @modal_barrier
    def forget_chrome_domain(self):
        value,ok=QInputDialog.getText(self,'Oublier un domaine Chrome','Domaine (sans URL), sous-domaines inclus. Les futures visites pourront encore être importées.')
        if not ok: return
        try:
            domains=chrome_sync.normalize_domains(value)
            if len(domains)!=1: raise ValueError('Indiquez un seul domaine.')
        except ValueError as exc:
            QMessageBox.warning(self,'Oubli impossible',str(exc)); return
        db,domain=storage.DB_PATH,domains[0]
        self.submit_maintenance('Comptage du domaine Chrome',lambda:storage.chrome_domain_count(db,domain),
            lambda count:self.confirm_forget_domain(db,domain,count),
            lambda exc: QMessageBox.warning(self,'Oubli impossible',str(exc)))

    @modal_barrier
    def confirm_forget_domain(self,db,domain,count):
        if db!=storage.DB_PATH: return
        if QMessageBox.question(self,'Oubli de domaine',f'Au contrôle : {count} trace(s) de {domain}. Supprimer les traces de ce domaine et bloquer la réimportation des visites anciennes dans cette base ? Les anciennes sauvegardes sont inchangées.',QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes:
            return
        if getattr(self,'_chrome_cache',None) is not None: self._chrome_cache=details.ChromeCache()
        def complete(count):
            self.refresh_table(); self.status.setText(f'{count} trace(s) Chrome oubliée(s).')
        self.submit_maintenance('Oubli de domaine Chrome',lambda:storage.forget_chrome_domain(db,domain),complete,
            lambda exc: QMessageBox.warning(self,'Oubli impossible',str(exc)))

    @modal_barrier
    def disable_forget_chrome(self):
        if not self._chrome_config_valid:
            QMessageBox.warning(self,'Réglages invalides','Réparez les réglages Chrome avant cet effacement.')
            return
        if QMessageBox.question(self,'Désactiver et effacer Chrome','Désactiver la synchronisation, supprimer toutes les visites Chrome de cette base et empêcher leur retour ? Les autres sources et anciennes sauvegardes restent intactes.',QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes:
            return
        try:
            cfg=self._chrome_schedule.config
            manual=chrome_sync.Settings(chrome_sync.MANUAL,cfg.profile,cfg.domains)
            chrome_sync.save(storage.DATA_DIR,manual)
            self._chrome_schedule.reset(manual)
            self._chrome_cache=details.ChromeCache()
            self._chrome_last='Synchronisation désactivée.'
            self.update_chrome_status(); self.sync_live_status()
        except Exception as exc:
            QMessageBox.warning(self,'Opération interrompue','Vérifiez l’état de synchronisation ; l’effacement n’est pas confirmé. '+type(exc).__name__)
            return
        db=storage.DB_PATH
        def complete(count):
            self.refresh_table(); self.status.setText(f'{count} visite(s) Chrome oubliée(s).')
        self.submit_maintenance('Effacement Chrome',lambda:storage.forget_all_chrome(db),complete,
            lambda exc: QMessageBox.warning(self,'Opération interrompue','La synchronisation est désactivée ; l’effacement n’est pas confirmé. '+type(exc).__name__))

    def chrome_cleanup_allowed(self):
        reader=getattr(self,'_chrome_reader',None)
        if reader is not None and (reader.busy or getattr(reader, "quarantined", False) or self._chrome_request is not None):
            QMessageBox.information(self,'Lecture en cours','Attendez la fin de la lecture Chrome avant le nettoyage.')
            return False
        return True

    @modal_barrier
    def cleanup_chrome_temps(self):
        if not self.chrome_cleanup_allowed(): return
        self.submit_maintenance('Recherche des copies temporaires',details.owned_temp_orphans,
            self.confirm_cleanup_chrome,lambda _: QMessageBox.warning(self,'Nettoyage interrompu','Vérifiez les fichiers temporaires localement.'))

    @modal_barrier
    def confirm_cleanup_chrome(self,candidates):
        if not self.chrome_cleanup_allowed(): return
        if not candidates:
            QMessageBox.information(self,'Copies temporaires','Aucune copie marquée ancienne détectée. Les copies d’anciennes versions sans marqueur ne sont pas supprimées automatiquement.')
            return
        if QMessageBox.question(self,'Copies temporaires Chrome',f'{len(candidates)} copie(s) temporaire(s) marquée(s) de plus d’une heure. Supprimer uniquement ces copies ? L’historique Chrome et O.R.B.I.T. ne sont pas supprimés.',QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes:
            return
        self.submit_maintenance('Nettoyage des copies temporaires',lambda:details.cleanup_owned_temp(candidates),
            lambda count:self.status.setText(f'{count} copie(s) temporaire(s) supprimée(s).'),
            lambda _: QMessageBox.warning(self,'Nettoyage interrompu','Vérifiez les fichiers temporaires localement. Aucun dossier non identifié n’est supprimé.'))

    def show_privacy(self):
        QMessageBox.information(self, 'Ce que O.R.B.I.T. enregistre',
            'Références Windows : noms, chemins et dates disponibles des raccourcis ; RecentDocs sans date individuelle. '
            'Journal local : exécutables et dossiers Explorer au premier plan, disparitions de fenêtres et durées indicatives. Démarre par défaut à l’ouverture d’ORBIT ; réglage désactivable dans Paramètres. Aucun démarrage avec Windows.\n\n'
            'Le journal de premier plan ne lit aucune frappe, clic, URL, titre de fenêtre, capture ou contenu de fichier. Le filtre d’inactivité facultatif lit uniquement un délai. Aucun envoi de données par O.R.B.I.T. '
            'Imports facultatifs : visites Chrome (hôte seul par défaut ; chemin ou URL détaillée et titre avec consentement ; filtrage des identifiants connus, non exhaustif ; anciennes traces inchangées), manuelles ou synchronisées selon consentement enregistré pour un profil ; dernier jeu déclaré par Steam et références de médias VLC sans date fiable sont importables manuellement ; VLC et une bibliothèque Steam choisie peuvent aussi être synchronisés avec consentement lorsque le journal est actif. Les synchronisations Chrome peuvent créer une copie brute temporaire locale, supprimée normalement mais susceptible de subsister après un arrêt brutal. Ils restent dans la base en clair ; pas de synchronisation des suppressions depuis les logiciels sources. La vue Processus Windows est un instantané non conservé. '
            'Les chemins locaux peuvent désigner des ressources redirigées ; les chemins réseau explicites ne sont pas vérifiés.\n\n'
            'Base et sauvegardes en clair. Les exclusions s’appliquent aux futures traces, pas aux copies existantes. '
            'Suspendre la collecte arrête les nouveaux scans et observations jusqu’à reprise manuelle.')

    @modal_barrier
    def configure_vlc_auto(self, *_):
        WorkspaceMixin.configure_vlc_auto(self)

    @modal_barrier
    def configure_steam_auto(self, *_):
        WorkspaceMixin.configure_steam_auto(self)

    def toggle_live(self, *_):
        if getattr(self,'_collection_paused',False):
            self.status.setText('Reprends la collecte avant de démarrer le journal.')
            return
        if self.collector.enabled:
            self.stop_live(user=True)
            return
        if getattr(self, "_worker", None) is not None and not self.worker_idle():
            return
        answer = QMessageBox.question(self, "Journal de cette session",
            "Enregistrer localement les logiciels au premier plan, les dossiers Explorer affichés et la disparition des fenêtres déjà observées, une fois par seconde ?\n\n"
            "Les durées indicatives au premier plan sont écrites par lots (environ 15 secondes). Un arrêt brutal peut perdre le tampon. Aucune frappe, clic, titre de fenêtre ou contenu n’est enregistré. Le journal de premier plan ne lit pas les URL ; l’import Chrome séparé, si tu l’as autorisé, peut se synchroniser pendant ce journal. "
            "Le journal continue si la fenêtre est masquée dans la zone de notification. "
            "Tu peux l’arrêter à tout moment ; Quitter O.R.B.I.T. met fin à la session.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes or getattr(self,"_collection_paused",False) or getattr(self,"_quitting",False):
            return
        CollectionMixin.start_live_authorized(self)

    def start_live_authorized(self):
        if self.collector.enabled or getattr(self,"_collection_paused",False) or getattr(self,"_quitting",False):
            return
        if getattr(self, '_worker', None) is not None:
            def start():
                self.collector.usage.flush()
                self.collector.handle(Command.START)
            def started(_value):
                self.sync_live_status()
                if not self._pending_stop and not self._quitting and not self._collection_paused:
                    self.live_timer.start(1000)
            if not self.submit_job('démarrage', start, started):
                self.status.setText('Une collecte est en cours ; réessayez de démarrer.')
            return
        try:
            self.collector.usage.flush()
        except Exception:
            sources.logger.exception("Durées en attente")
            QMessageBox.warning(self, "Journal indisponible", "Impossible d’enregistrer les durées en attente. Vérifiez le stockage.")
            return
        self.collector.handle(Command.START)
        self.sync_live_status()
        self.live_timer.start(1000)

    def poll_live(self):
        if getattr(self, '_worker', None) is not None:
            if not self._quitting and not self._pending_stop and not self._collection_paused:
                self.submit_job('observation', self.collector.tick, self.present_live_result)
            return
        CollectionMixin.present_live_result(self, self.collector.tick())

    def present_live_result(self, result):
        if result.stopped:
            self.live_timer.stop()
        if result.state_changed:
            self.sync_live_status()
        if result.message:
            self.status.setText(result.message)
        if result.stopped and self.tray is not None:
            self.tray.showMessage("O.R.B.I.T. — Journal arrêté", "Cinq erreurs consécutives. Relancez le journal après vérification.")
        # Une erreur de rendu ne doit pas arrêter la collecte.
        if result.added and self.isVisible() and not self.isMinimized():
            try:
                self.refresh_automatic()
            except Exception:
                sources.logger.exception("Échec actualisation de l’affichage")
