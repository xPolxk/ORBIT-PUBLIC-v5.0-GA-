"""Notification-area lifecycle and recoverable shell availability."""
from PySide6.QtWidgets import QSystemTrayIcon, QMenu
from orbit.ui.branding import app_icon


class TrayMixin:
    def setup_tray(self):
        """Ne masque jamais la fenêtre si aucune zone de notification n'est disponible."""
        if not QSystemTrayIcon.isSystemTrayAvailable():
            self.tray_hint.setText("Zone de notification indisponible : la croix quitte.")
            return
        self.tray = QSystemTrayIcon(app_icon(), self)
        self.tray_menu = QMenu(self)
        self.tray_menu.addAction("Afficher O.R.B.I.T.", self.restore_from_tray)
        self.tray_live_action = self.tray_menu.addAction("Démarrer le journal", self.tray_toggle_live)
        self.tray_pause_action = self.tray_menu.addAction("Suspendre la collecte", self.toggle_collection_pause)
        self.tray_menu.addSeparator()
        self.tray_close_action = self.tray_menu.addAction("Réduire à la fermeture")
        self.tray_close_action.setCheckable(True)
        self.tray_close_action.setChecked(self.close_to_tray)
        self.set_close_to_tray(self.close_to_tray)
        self.tray_close_action.toggled.connect(self.set_close_to_tray)
        self.tray_menu.addSeparator()
        self.tray_menu.addAction("Quitter O.R.B.I.T.", self.quit_application)
        self.tray.setContextMenu(self.tray_menu)
        self.tray.activated.connect(self.tray_activated)
        self.sync_live_status()
        self.tray.show()

    def ensure_tray_available(self):
        """Retry shell availability; never strand a hidden application."""
        if self._quitting or getattr(self, "_session_ending", False):
            return
        if not QSystemTrayIcon.isSystemTrayAvailable():
            self._tray_was_unavailable=True
            self.tray_hint.setText("Zone de notification indisponible : la croix quitte.")
            if not self.isVisible():
                self.restore_from_tray()
            return
        recovered=getattr(self,"_tray_was_unavailable",False)
        self._tray_was_unavailable=False
        if self.tray is None:
            self.setup_tray()
        elif recovered or not self.tray.isVisible():
            if recovered: self.tray.hide()
            self.tray.show()
            self.set_close_to_tray(self.close_to_tray)

    def set_close_to_tray(self, enabled):
        self.close_to_tray = bool(enabled)
        self.tray_hint.setText("Croix / Alt+F4 : zone de notification" if enabled else "Croix / Alt+F4 : quitter")

    def tray_activated(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.restore_from_tray()

    def restore_from_tray(self):
        self.show()
        if self.isMinimized():
            self.showNormal()
        self.raise_()
        self.activateWindow()
        if not self.view_paused and self.current_page == 0:
            self.refresh_table()

    def tray_toggle_live(self):
        # Demande de consentement visible avant chaque démarrage, même depuis le tray.
        if not self.collector.enabled:
            self.restore_from_tray()
        self.toggle_live()

