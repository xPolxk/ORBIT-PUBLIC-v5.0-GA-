"""DataActions responsibilities extracted from MainWindow; owner-thread contract unchanged."""
from threading import Event
from orbit.core.db import connection
from orbit.core import history
from orbit.core import storage
from orbit.core import chrome_sync
from orbit.core import explorer
from orbit.core.controller import Command
from orbit.core.worker import SerialWorker
from orbit.ui import polling
from pathlib import Path
from datetime import datetime
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from PySide6.QtWidgets import QMessageBox
from PySide6.QtWidgets import QFileDialog
from PySide6.QtWidgets import QMenu
from orbit.collectors import sources
from orbit.collectors import details
from orbit.ui.annex_view import AnnexMixin
from orbit.ui.window_common import APP_NAME, APP_VERSION, modal_barrier, open_chrome_address, open_path

class DataActionsMixin:
    def selected_path(self):
        if getattr(self,"_history_reader",None) is not None and self._displayed_filters is None:
            return ""
        item = self.tree.currentItem()
        if not item or item.parent() is None:
            return ""
        return item.data(0, Qt.UserRole) or ""

    def open_selected(self, item, _column=0):
        if getattr(self,"_history_reader",None) is not None and self._displayed_filters is None:
            return
        if item is None or item.parent() is None:
            return
        path = item.data(0, Qt.UserRole)
        data = item.data(1, Qt.UserRole)
        if isinstance(data, (tuple,list)) and len(data)>4 and data[4] in details.IMPORT_SOURCES:
            return  # Imported data is inert; copying is explicit.
        if path:
            open_path(path)
        else:
            QMessageBox.information(
                self, "Chemin non disponible",
                "Cette entrée provient d'une source qui ne fournit que le nom du fichier "
                "(registre RecentDocs), sans chemin complet : impossible de l'ouvrir automatiquement."
            )

    def show_details(self, item, _column=0):
        self.inspect_item(item)

    def context_menu(self, pos):
        if getattr(self,"_history_reader",None) is not None and self._displayed_filters is None:
            return
        item = self.tree.itemAt(pos)
        if item is None or item.parent() is None:
            return
        path = item.data(0, Qt.UserRole)
        event_id = item.data(2, Qt.UserRole)
        ids = self.selected_event_ids() if item.isSelected() else [event_id]
        menu = QMenu(self)
        archive_action = menu.addAction("Archiver la sélection" if len(ids) > 1 else "Archiver cette trace")
        restore_action = menu.addAction("Annuler l’archivage manuel")
        menu.addSeparator()
        details_action = menu.addAction("Détail de la trace")
        open_action = menu.addAction("Ouvrir le fichier / dossier")
        folder_action = menu.addAction("Ouvrir l'emplacement")
        copy_action = menu.addAction("Copier le chemin")
        metadata = item.data(1, Qt.UserRole)
        imported = isinstance(metadata, (tuple,list)) and len(metadata)>4 and metadata[4] in details.IMPORT_SOURCES
        web = bool(imported and metadata[4]==details.CHROME and metadata[3] in (details.CAT_WEB,details.CAT_DOWNLOAD) and details.chrome_url(path,chrome_sync.FULL))
        if web:
            open_action.setText("Ouvrir l’adresse dans le navigateur…")
        if imported:
            open_action.setEnabled(web)
            folder_action.setEnabled(False)
        if not path:
            open_action.setEnabled(False)
            folder_action.setEnabled(False)
            copy_action.setEnabled(False)
            menu.addSeparator()
            info_action = menu.addAction("Chemin non disponible (nom seul)")
            info_action.setEnabled(False)
        chosen = menu.exec(self.tree.viewport().mapToGlobal(pos))
        if chosen == archive_action:
            self.archive_selected(ids)
            return
        if chosen == restore_action:
            self.restore_selected_archive(ids)
            return
        if chosen == details_action:
            self.show_details(item)
            return
        if not path:
            return
        if chosen == open_action and web:
            open_chrome_address(self,path)
        elif chosen == open_action and not imported:
            open_path(path)
        elif chosen == folder_action and not imported:
            self.open_metadata_location(metadata)
        elif chosen == copy_action:
            QApplication.clipboard().setText(path)
            self.status.setText("Chemin copié.")

    def selected_event_ids(self):
        if getattr(self,"_history_reader",None) is not None and self._displayed_filters is None:
            return []
        items = self.tree.selectedItems()
        return [rid for item in items if isinstance(rid := item.data(2, Qt.UserRole), int)]

    def archive_selected(self, ids=None):
        ids = self.selected_event_ids() if ids is None else ids
        if not ids:
            self.status.setText("Sélectionnez une ou plusieurs traces à archiver.")
            return
        db,ids=storage.DB_PATH,tuple(ids)
        self.apply_archive_change(lambda: history.archive_recent(db, ids),
                                  "trace(s) récente(s) archivée(s).")

    def archive_all_recent(self):
        answer = QMessageBox.question(self, "Archiver tout le récent",
            "Archiver toutes les traces récentes, y compris celles masquées par les filtres ?\n\n"
            "Aucune donnée ne sera supprimée. Les nouvelles traces resteront dans l’historique.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer == QMessageBox.Yes:
            db=storage.DB_PATH
            self.apply_archive_change(lambda: history.archive_recent(db),
                                      "trace(s) récente(s) archivée(s).")

    def restore_selected_archive(self, ids=None):
        ids = self.selected_event_ids() if ids is None else ids
        if not ids:
            self.status.setText("Sélectionnez une ou plusieurs traces à désarchiver.")
            return
        db,ids=storage.DB_PATH,tuple(ids)
        self.apply_archive_change(lambda: history.restore_manual_archive(db, ids),
            "marquage(s) manuel(s) retiré(s). Les traces de 2 h ou plus restent archivées.")

    def apply_archive_change(self, operation, message):
        def complete(count):
            self.refresh_table()
            if isinstance(self,AnnexMixin): self.notify_annex(f"{count} {message}")
            else: self.status.setText(f"{count} {message}")
        self.submit_maintenance('Archivage',operation,complete,
            lambda exc: QMessageBox.warning(self,"Archivage impossible",str(exc)))

    # ------------------------------------------------------------------
    # Stockage et export
    # ------------------------------------------------------------------

    @modal_barrier
    def choose_storage(self):
        old=storage.DB_PATH
        current=str(old.parent.parent) if old else str(Path.home())
        folder=QFileDialog.getExistingDirectory(self,"Choisir le disque et le dossier de stockage",current)
        if not folder or not self.worker_idle():
            return
        def operation():
            self.collector.usage.flush()
            result=storage.save_storage_path(folder)
            if result!=old:
                self.collector.session=self.collector.session_factory()
            return result
        def complete(result):
            if result!=old:
                self._chrome_cache=details.ChromeCache()
                self._temporary_storage=False
                self.setWindowTitle(f'{APP_NAME} — {APP_VERSION}')
            self.refresh_after_maintenance()
            self.status.setText(f'Stockage défini sur : {result}')
            QMessageBox.information(self,'Stockage modifié',f'Base utilisée :\n{result}\n\nLa base originale n’a pas été supprimée.')
        self.submit_maintenance('Changement de stockage',operation,complete,
            lambda exc: QMessageBox.critical(self,'Changement impossible',str(exc)))

    @modal_barrier
    def clear_history(self):
        answer = QMessageBox.question(
            self, "Effacer l’historique",
            "Supprimer définitivement toutes les entrées de l’historique et les durées mesurées ?\n\n"
            f"Base concernée :\n{storage.DB_PATH}\n\n"
            "Cette action ne supprime pas les anciennes sauvegardes ni les journaux. Elle ne garantit pas l’effacement physique sur SSD.\n"
            "Les références Windows encore présentes peuvent réapparaître. Les synchronisations VLC et Steam seront désactivées avant effacement ; une réactivation peut réimporter les références encore présentes. Les visites Chrome, Edge et Firefox datées au plus tard au moment de cet effacement ne seront plus importées dans cette base. Les signaux System peuvent être réimportés volontairement.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer != QMessageBox.Yes or not self.worker_idle():
            return
        try:
            if getattr(self,"_vlc_auto",False):
                self.set_vlc_auto(False)
            if getattr(self,"_steam_path",None):
                self.set_steam_auto(None)
            if getattr(self,'_chrome_cache',None) is not None:
                self._chrome_cache = details.ChromeCache()
        except Exception as exc:
            QMessageBox.critical(self,'Suppression impossible',str(exc))
            return
        db=storage.DB_PATH
        def operation():
            storage.clear_activity(db)
            self.collector.handle(Command.CLEAR_USAGE)
        def complete(_):
            self.refresh_after_maintenance()
            self.status.setText('Historique effacé.')
        self.submit_maintenance('Effacement',operation,complete,
            lambda exc: QMessageBox.critical(self,'Suppression impossible',str(exc)))

    @modal_barrier
    def backup_history(self):
        if QMessageBox.question(self, "Confidentialité de la sauvegarde", "La copie contient tout l’historique en clair, avec les chemins personnels. La stocker dans un endroit privé ?", QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        default = str(Path.home() / datetime.now().strftime("ORBIT-sauvegarde-%Y%m%d-%H%M%S.db"))
        path, _ = QFileDialog.getSaveFileName(self, "Sauvegarder tout l’historique", default, "Base SQLite (*.db)")
        if not path or not self.worker_idle():
            return
        db=storage.DB_PATH
        def operation():
            self.collector.usage.flush()
            return storage.backup_to(path,source=db)
        def complete(result):
            self.status.setText('Sauvegarde terminée.')
            QMessageBox.information(self,"Sauvegarde terminée",f"Copie de toute la base (archives comprises) :\n{result}")
        self.submit_maintenance('Sauvegarde',operation,complete,
            lambda exc: QMessageBox.critical(self,'Sauvegarde impossible',str(exc)))

    @modal_barrier
    def restore_history(self):
        source,_=QFileDialog.getOpenFileName(self,'Choisir une sauvegarde','','Base SQLite (*.db *.bak)')
        if not source or not self.worker_idle():
            return
        db=storage.DB_PATH
        def preview():
            info=storage.backup_info(source)
            with connection(db,readonly=True,timeout=5) as con:
                count=con.execute('SELECT count(*) FROM events').fetchone()[0]
            return count,info
        self.submit_maintenance('Contrôle de la sauvegarde',preview,
            lambda result:self.confirm_restore(source,db,result),
            lambda exc: QMessageBox.warning(self,'Sauvegarde invalide',str(exc)))

    @modal_barrier
    def confirm_restore(self,source,db,preview):
        if db!=storage.DB_PATH:
            self.status.setText('Stockage modifié depuis le contrôle ; relancez la restauration.')
            return
        current,(count,intervals,version)=preview
        folder=QFileDialog.getExistingDirectory(self,'Choisir un nouveau dossier de stockage')
        if not folder:
            return
        if QMessageBox.question(self,'Restaurer une copie',f'Au contrôle : base actuelle {current} traces ; sauvegarde {count} traces, {intervals} intervalles, schéma {version}.\n\nCréer une nouvelle base et l’utiliser ? L’original et la sauvegarde restent intacts. Une ancienne sauvegarde peut réintroduire des données précédemment oubliées.',QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes:
            return
        def operation():
            self.collector.usage.flush()
            result=storage.restore_backup(source,folder)
            self.collector.session=self.collector.session_factory()
            return result
        def complete(result):
            self._chrome_cache=details.ChromeCache()
            self._temporary_storage=False
            self.setWindowTitle(f'{APP_NAME} — {APP_VERSION}')
            self.refresh_after_maintenance()
            self.status.setText('Restauration terminée.')
            QMessageBox.information(self,'Restauration terminée',f'Nouvelle base : {result}\nLes fichiers originaux sont conservés.')
        self.submit_maintenance('Restauration',operation,complete,
            lambda exc: QMessageBox.critical(self,'Restauration impossible',str(exc)))

    def database_info(self):
        db=storage.DB_PATH
        def read():
            count,intervals,version=storage.backup_info(db)
            return count,intervals,version,Path(db).stat().st_size/1024**2
        def complete(result):
            count,intervals,version,size=result
            self.status.setText('Contrôle terminé.')
            QMessageBox.information(self,'Base locale',f'Intégrité : OK\nSchéma : {version}\n{count} traces et {intervals} intervalles\nTaille du fichier : {size:.2f} Mio')
        self.submit_maintenance('Contrôle de la base',read,complete,
            lambda exc: QMessageBox.warning(self,'Contrôle impossible',str(exc)))

    def start_parallel_export(self,action,success,failure):
        worker=None
        try:
            worker=SerialWorker(logger=sources.logger)
            if not worker.submit('export CSV',action):
                raise RuntimeError('Lecteur d’export indisponible.')
        except Exception as exc:
            if worker is not None:
                worker.close(timeout=.2)
            failure(exc)
            return
        self._export_worker=worker
        self._export_callbacks=(success,failure)
        polling.set_active(self,True)
        self.status.setText('Export en cours (WAL) ; le journal reste disponible. Annuler export pour interrompre.')

    def process_parallel_export(self):
        worker=self._export_worker
        result=worker.poll()
        if result is None:
            return
        success,failure=self._export_callbacks
        self._export_callbacks=None
        self._export_worker=None
        worker.close(timeout=.2)
        if result.error is not None:
            failure(result.error)
        else:
            success(result.value)
        if self._quitting and not self._session_ending:
            self.close()

    def export_csv(self):
        if self._export_cancel is not None:
            self._export_cancel.set()
            self.status.setText('Annulation de l’export demandée…')
            return
        dialog=QMessageBox(self)
        dialog.setWindowTitle('Confidentialité de l’export')
        dialog.setText('CSV : traces filtrées en clair, avec ou sans noms, chemins et remarques ; dates conservées. JSON agrégé : uniquement des comptes par source et type de preuve, sans dates ni traces individuelles. Les comptes peuvent rester sensibles.')
        full=dialog.addButton('Complet',QMessageBox.ActionRole)
        anonymous=dialog.addButton('CSV sans noms ni chemins',QMessageBox.ActionRole)
        aggregate=dialog.addButton('JSON agrégé',QMessageBox.ActionRole)
        dialog.addButton(QMessageBox.Cancel)
        dialog.exec()
        selected=dialog.clickedButton()
        if selected not in (full,anonymous,aggregate): return
        json_export=selected==aggregate
        path, _ = QFileDialog.getSaveFileName(self, "Exporter toutes les traces filtrées", "statistiques_traces.json" if json_export else "historique_activite.csv", "Fichier JSON (*.json)" if json_export else "Fichier CSV (*.csv)")
        if not path or not self.worker_idle():
            return
        if self._displayed_filters is None:
            QMessageBox.warning(self,'Export impossible','Aucune vue valide à exporter. Vérifiez les filtres.'); return
        db=storage.DB_PATH; filters=self._displayed_filters; now=self._view_as_of
        anonymize = selected==anonymous
        cancel=Event(); self._export_progress=0
        def progress(count): self._export_progress=count
        def action(require_wal=False):
            if json_export:
                return explorer.export_aggregate(db,path,filters,today=datetime.fromtimestamp(now).date(),now=now,
                    cancelled=cancel.is_set,progress=progress,require_wal=require_wal)
            return history.export_filtered(db,path,filters,today=datetime.fromtimestamp(now).date(),now=now,
                anonymize=anonymize,cancelled=cancel.is_set,progress=progress,require_wal=require_wal)
        def cleanup():
            self._export_cancel=None
            self.export_button.setText('Exporter')
        def success(count):
            cleanup(); self.status.setText(f'Export terminé : {count} trace(s) · {path}')
        def failure(exc):
            cleanup()
            if isinstance(exc,history.ExportCancelled): self.status.setText(str(exc))
            elif not self._quitting: QMessageBox.warning(self,'Export impossible',str(exc))
        if self._worker is not None:
            def dispatch():
                # Probe actual SQLite mode in the writer, never on the GUI.
                # DELETE retains the previous serialized behavior and no extra
                # private database copy is created. Only eligible WAL can fork.
                if not cancel.is_set() and storage.wal_eligible(db):
                    with connection(db,readonly=True,timeout=1) as con:
                        if con.execute('PRAGMA journal_mode').fetchone()[0].lower()=='wal':
                            return None
                return action()
            def dispatched(count):
                if count is not None:
                    success(count)
                elif cancel.is_set() or self._quitting:
                    failure(history.ExportCancelled('Export annulé ; destination inchangée.'))
                else:
                    self.start_parallel_export(lambda:action(True),success,failure)
            if self.submit_job('export',dispatch,dispatched,failure):
                self._export_cancel=cancel
                self.status.setText('Export en cours ; journal temporairement réservé en mode DELETE. Annuler export pour interrompre.')
            return
        try: success(action())
        except Exception as exc: failure(exc)
