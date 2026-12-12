"""ChromeSync responsibilities extracted from MainWindow; owner-thread contract unchanged."""
from orbit.core import storage
from orbit.core import chrome_sync
from orbit.core import startup
from orbit.ui import polling
import time
from datetime import datetime
from PySide6.QtWidgets import QMessageBox
from PySide6.QtWidgets import QFileDialog
from PySide6.QtWidgets import QInputDialog
from orbit.collectors import sources
from orbit.collectors import details
from orbit.ui.window_common import modal_barrier

class ChromeSyncMixin:
    def load_chrome_settings(self, prepared=None):
        config,valid=startup.chrome_configuration() if prepared is None else (prepared.chrome,prepared.chrome_valid)
        self._chrome_schedule.reset(config)
        self._chrome_config_valid=valid
        if not valid:
            self._chrome_last='Réglages illisibles : import bloqué jusqu’à reconfiguration.'
        elif config.mode == chrome_sync.MANUAL and config.profile:
            self._chrome_last='Mode manuel ; réautorisez le profil pour reprendre la synchronisation.'
        self._chrome_cache=details.ChromeCache()
        self.update_chrome_status()

    def update_chrome_status(self):
        cfg = self._chrome_schedule.config
        label = f'Chrome : {chrome_sync.LABELS[cfg.mode]} · {chrome_sync.PRECISION_LABELS[cfg.precision]}'
        if self._collection_paused:
            label += ' · suspendu'
        elif cfg.mode == chrome_sync.AUTOMATIC and not self.collector.enabled:
            label += ' · journal arrêté'
        if cfg.mode != chrome_sync.MANUAL:
            label += ' · téléchargements ' + ('autorisés' if cfg.downloads else 'non autorisés (Configurer…)')
        text = label + '\n' + self._chrome_last
        if getattr(self,"_chrome_rendered_status",None) != text:
            self.chrome_status.setText(text)
            self._chrome_rendered_status = text

    @modal_barrier
    def configure_chrome_sync(self, *_):
        if not self.worker_idle():
            return
        previous = self._chrome_schedule.config
        labels = [chrome_sync.LABELS[m] for m in chrome_sync.MODES]
        label, ok = QInputDialog.getItem(self, 'Synchronisation Chrome',
            'Choisissez quand importer les visites déjà enregistrées par Chrome. Manuel désactive les imports automatiques.',
            labels, chrome_sync.MODES.index(previous.mode), False)
        if not ok or label not in labels:
            return
        mode = chrome_sync.MODES[labels.index(label)]
        profile = previous.profile
        path = None
        try:
            if mode != chrome_sync.MANUAL:
                start = chrome_sync.chrome_root() / (profile or 'Default')
                path,_ = QFileDialog.getOpenFileName(self, 'History de mon propre profil Chrome', str(start), 'History (History)')
                if not path:
                    return
                profile = chrome_sync.selected_profile(path)
            text, ok = QInputDialog.getMultiLineText(self, 'Domaines exclus',
                'Un domaine par ligne (ex. example.com), sous-domaines inclus. Les exclusions ne suppriment pas les anciennes visites.', '\n'.join(previous.domains))
            if not ok:
                return
            precision_labels=[chrome_sync.PRECISION_LABELS[p] for p in chrome_sync.PRECISIONS]
            choice,ok=QInputDialog.getItem(self,'Précision Internet',
                'Les titres et adresses détaillés sont privés ; les chemins peuvent aussi contenir des secrets. Le réglage concerne les nouvelles traces.',
                precision_labels,chrome_sync.PRECISIONS.index(previous.precision),False)
            if not ok or choice not in precision_labels: return
            precision=chrome_sync.PRECISIONS[precision_labels.index(choice)]
            config = chrome_sync.Settings(mode, profile, chrome_sync.normalize_domains(text),precision,mode != chrome_sync.MANUAL)
            if (mode != chrome_sync.MANUAL or precision != chrome_sync.DOMAIN) and QMessageBox.question(self, 'Consentement à la synchronisation Chrome',
                'J’autorise O.R.B.I.T. à importer l’historique de mon propre profil Chrome selon le mode et la précision choisis. '
                'Cette autorisation inclut les téléchargements (chemin local, état, taille et URL selon la précision choisie). '
                'Une copie temporaire locale peut contenir l’historique Chrome brut (jusqu’à 256 Mio) ; elle est supprimée en fin de lecture normale, mais un arrêt brutal peut la laisser. '
                f'Précision : {chrome_sync.PRECISION_LABELS[precision]}. Titres en mode détaillé ; les paramètres sensibles connus sont filtrés, mais des données privées peuvent subsister. Base et sauvegardes en clair. '
                'Les anciennes visites importées peuvent encore contenir des chemins privés. Aucun envoi réseau. Les suppressions dans Chrome ne sont pas répercutées. '
                'Le mode Manuel désactive la synchronisation ; Suspendre la collecte bloque les nouvelles demandes. Continuer ?',
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
            if not self.worker_idle():
                return
            directory = storage.DATA_DIR
            def save():
                try:
                    if path is not None:
                        details.checked_local(path)
                    chrome_sync.save(directory, config)
                except Exception:
                    raise RuntimeError('Réglages Chrome non enregistrés.') from None
            def complete(_):
                self._chrome_schedule.reset(config)
                self._chrome_cache = details.ChromeCache()
                self._chrome_config_valid = True
                self._chrome_last = 'Réglages enregistrés.'
                self.update_chrome_status()
                self.sync_live_status()
            self.submit_maintenance('Réglages Chrome', save, complete,
                lambda _: QMessageBox.warning(self, 'Réglage Chrome impossible',
                    'Profil ou stockage invalide. Les réglages précédents sont conservés.'))
        except (OSError, ValueError, TypeError):
            QMessageBox.warning(self, 'Réglage Chrome impossible', 'Profil, domaines ou stockage invalides. Les réglages précédents sont conservés.')

    def maybe_sync_chrome(self):
        # Timer lives on the UI thread; only the serial worker reads the source.
        schedule = self._chrome_schedule
        if not self._chrome_config_valid or self._worker is None or getattr(self,'_temporary_storage',False) or getattr(self,'_modal_barrier',False) or getattr(self,'_maintenance_active',False):
            return
        reader=getattr(self,'_chrome_reader',None)
        if reader is not None and (reader.busy or self._chrome_request is not None):
            started=getattr(self,'_chrome_read_started',None)
            if reader.busy and started is not None and time.monotonic()-started>=120 and not getattr(self,'_chrome_read_warned',False):
                self._chrome_read_warned=True
                self._chrome_last='Lecture Chrome lente ou bloquée ; reprise limitée à un lecteur de secours.'
                self.update_chrome_status()
            return
        now = time.monotonic()
        if not schedule.due(now, live=self.collector.enabled,
                paused=self._collection_paused, busy=(reader is None and self._worker.busy) or self._pending_stop or self._pending_scan is not None,
                closing=self._quitting or self._session_ending):
            self.update_chrome_status()
            return
        config = schedule.config
        db, rules = storage.DB_PATH, sources.EXCLUSIONS
        cache = getattr(self,'_chrome_cache',None)
        def run():
            try:
                return details.chrome_sync_import(db,config.path(),rules,domains=config.domains,cache=cache,precision=config.precision,**({"downloads": True} if config.downloads else {}))
            except Exception:
                # No paths or raw URLs in the worker exception/log.
                raise RuntimeError('Lecture Chrome indisponible (base verrouillée, instable, exclue ou incompatible).') from None
        def complete(result):
            if reader is not None:
                self._chrome_request=self._chrome_prepared=None
            schedule.finished(time.monotonic())
            self._chrome_last = f'{datetime.now():%H:%M:%S} · {result.inserted} nouvelles, {result.ignored} ignorées.'
            if result.limited:
                self._chrome_last += ' Rattrapage partiel : nouvelle page ou vérification prévue.'
                schedule.more_pages(time.monotonic())
            if result.downloads_limited:
                self._chrome_last += ' Téléchargements : limite de lecture atteinte.'
            if result.downloads_unavailable:
                self._chrome_last += ' Téléchargements indisponibles (schéma ou lecture).'
            self.update_chrome_status()
            if result.inserted and not self._quitting and not self._collection_paused:
                self._last_auto_refresh=0.0
                self.refresh_automatic()
        def failed(_exc):
            if reader is not None:
                self._chrome_request=self._chrome_prepared=None
            schedule.failed(time.monotonic())
            self._chrome_last = 'Import reporté : Chrome verrouillé, instable, exclu ou incompatible.'
            if config.mode == chrome_sync.STARTUP:
                self._chrome_last += ' Nouvelle tentative différée si disponible.'
            self.update_chrome_status()
        if reader is None:
            # Standalone/test contexts without the second lane.
            accepted=self.submit_job('synchronisation Chrome',run,complete,failed)
        else:
            def read():
                try:
                    return details.prepare_chrome(db,config.path(),rules,domains=config.domains,cache=cache,precision=config.precision,**({"downloads": True} if config.downloads else {}))
                except Exception:
                    raise RuntimeError('Lecture Chrome indisponible.') from None
            try:
                accepted=reader.submit('lecture Chrome',read)
            except Exception:
                schedule.accepted(now)
                schedule.failed(now)
                self._chrome_last='Lecteur Chrome indisponible ; nouvel essai différé.'
                self.update_chrome_status()
                return
            if accepted:
                self._chrome_request=(config,db,rules,cache,complete,failed)
                self._chrome_prepared=None
                self._chrome_read_started=now
                self._chrome_read_warned=False
        if accepted:
            polling.set_active(self,True)
            schedule.accepted(now)
            self._chrome_last = 'Synchronisation en cours…'
            self.update_chrome_status()

    def process_chrome_reader(self):
        """Consume read-only result; commit only through the serial writer lane."""
        reader=getattr(self,'_chrome_reader',None)
        if reader is None or self._chrome_request is None:
            return
        config,db,rules,cache,complete,failed=self._chrome_request
        result=reader.poll()
        if result is not None:
            self._chrome_prepared=result
        prepared=self._chrome_prepared
        if prepared is None:
            return
        valid=(self._chrome_config_valid and config == self._chrome_schedule.config
               and cache is getattr(self,'_chrome_cache',None) and db == storage.DB_PATH
               and rules == sources.EXCLUSIONS and not getattr(self,'_temporary_storage',False) and not self._collection_paused
               and not self._quitting and not self._session_ending and not self._pending_stop
               and (config.mode != chrome_sync.AUTOMATIC or self.collector.enabled))
        if not valid:
            if config == self._chrome_schedule.config and not self._quitting and not self._session_ending:
                self._chrome_schedule.discarded()
            self._chrome_request=self._chrome_prepared=None
            self._chrome_last='Lecture annulée : consentement, réglage ou session modifiés.'
            self.update_chrome_status()
            return
        if getattr(self,'_modal_barrier',False):
            return
        if prepared.error is not None:
            self._chrome_request=self._chrome_prepared=None
            failed(prepared.error)
            return
        def write():
            try:
                return details.commit_chrome(db,prepared.value,domains=config.domains,cache=cache)
            except Exception:
                raise RuntimeError('Écriture Chrome indisponible.') from None
        if self.submit_job('écriture Chrome',write,complete,failed):
            # Keep request reserved until the writer callback acknowledges it.
            self._chrome_prepared=None
