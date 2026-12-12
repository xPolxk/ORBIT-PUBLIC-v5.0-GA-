import os
import ntpath
from threading import Event
from functools import wraps
import sys
from orbit import __version__
from orbit.ui import liquid_glass
from orbit.core.db import connection
from orbit.core import history, storage, analytics, chrome_sync, startup, explorer, explorer_workspace, trace_paths
from orbit.core.usage import Usage, IntervalBuffer
from orbit.core.controller import Collector, Command
from orbit.core.session_guard import desktop_observable
from orbit.core.worker import SerialWorker, ReadOnlyWorker, WorkerInitializationError
from orbit.core.history_reader import HistoryReader, LatestReader, Request
from orbit.core.reference_sync import ReferenceGroup
from orbit.core.manual_reader import ManualReader, Task
from orbit.ui import preferences, polling, responsiveness
from orbit.ui.tray import TrayMixin
from orbit.ui.workspace import WorkspaceMixin
from orbit.ui.navigation import NavButton, SECONDARY, sidebar_label
from orbit.ui.process_view import ProcessViewMixin
from orbit.ui.analytics import AnalyticsPage
import time
from pathlib import Path
from datetime import datetime, timedelta

from PySide6.QtCore import Qt, QTimer, QFileSystemWatcher, QDate, QLockFile, QSettings, QPropertyAnimation, QEasingCurve
from PySide6.QtGui import QFont, QColor
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QLineEdit, QPushButton, QTreeWidget, QTreeWidgetItem, QHeaderView,
    QFrame, QMessageBox, QFileDialog, QComboBox, QMenu, QAbstractItemView, QDateEdit, QSystemTrayIcon, QStackedWidget, QScrollArea, QInputDialog
)

from orbit.collectors import sources, live, details, system_preview, explorer_preview, historical_sources
from orbit.ui.splash import SplashScreen
from orbit.ui.branding import BRAND_SUBTITLE, set_wordmark
from orbit.ui.branding import app_icon
from orbit.ui import theme, annex
from orbit.ui.annex_view import AnnexMixin

from orbit.ui.window_common import APP_NAME, APP_VERSION, NAV_ITEMS, SCOPE_LABELS, NAV_CATEGORIES, RELIABILITY_COLORS, day_label, open_path, open_chrome_address, modal_barrier
from orbit.ui.chrome_controller import ChromeSyncMixin
from orbit.ui.collection_controller import CollectionMixin
from orbit.ui.inspection_controller import InspectionMixin
from orbit.ui.history_controller import HistoryMixin
from orbit.ui.data_controller import DataActionsMixin

MIN_SPLASH_MS = 0

def _safe_scan(fn, *args):
    """Isole une source de scan : une source qui échoue n'empêche jamais
    les autres de fonctionner (même garantie que sources.run_all_scans,
    appelée ici source par source pour pouvoir reporter une progression
    réelle à l'écran de démarrage entre chaque étape)."""
    return sources.run_scan(fn, *args)



class MainWindow(
    QMainWindow, ChromeSyncMixin, CollectionMixin, InspectionMixin, HistoryMixin,
    DataActionsMixin, TrayMixin, ProcessViewMixin, WorkspaceMixin, AnnexMixin,
):
    """Window composition, startup and native lifecycle; feature actions live in mixins."""
    def __init__(self, splash=None, *, prepared_startup=None):
        super().__init__()
        # Decide the native surface before setup_ui, winId or show.
        self._liquid_prepared=False
        self._liquid_shown=False
        self._appearance_applied_palette=None
        if liquid_glass.supported(QApplication.instance()):
            try:
                cfg=preferences.settings()
                glass=theme.Glass.parse(cfg.value(theme.GLASS_KEY,'')) if cfg.status()==QSettings.Status.NoError else theme.Glass()
                self._liquid_prepared=liquid_glass.prepare(self,QApplication.instance(),glass)
            except (OSError,RuntimeError,ValueError,TypeError,AttributeError):
                self._liquid_prepared=False
        self.setWindowTitle(f"{APP_NAME} — {APP_VERSION}")
        self.resize(1380, 790)
        self.setMinimumSize(960, 600)
        self.filter_category = "Tout"
        self.search_text = ""
        self.current_page = 0
        self.view_paused = False
        self._render_key = None
        self._view_as_of = None
        self._displayed_filters = None
        self._timed_range = None
        self._annex_journal_started=None
        self._last_auto_refresh = 0.0
        self._history_interaction_at = float("-inf")
        self._latency_probe = None
        self._idle_minutes = 0
        self._chrome_schedule = chrome_sync.Schedule()
        self._chrome_config_valid = True
        self._chrome_last = "Aucun import automatique cette session."
        self.collector = Collector(
            db_path=lambda: storage.DB_PATH,
            foreground_fn=lambda **kwargs: live.foreground(**kwargs),
            session_factory=live.Session,
            usage=Usage(sink=IntervalBuffer(lambda: storage.DB_PATH, analytics.record_intervals), track_totals=False),
            scan_fn=_safe_scan, full_scan_fn=sources.run_all_scans,
            clock=time.monotonic, logger=sources.logger,
            duration_allowed_fn=lambda:live.duration_allowed(self._idle_minutes),
            session_allowed_fn=lambda:desktop_observable() if os.name == "nt" else True)
        self._worker = None
        self._chrome_reader = None
        self._process_reader = None
        self._process_request = None
        self._history_reader = None
        self._analytics_reader = None
        self._history_pending_auto = False
        self._chrome_request = None
        self._chrome_prepared = None
        self._job_callback = None
        self._job_error = None
        self._maintenance_active = False
        self._export_cancel = None
        self._export_progress = 0
        self._export_worker = None
        self._export_callbacks = None
        self._pending_stop = False
        self._pending_user_stop = False
        self._pending_scan = None
        self._quit_after_worker = False
        self._writer_finalizing = False
        self.current_view = "history"
        self._quitting = False
        self._session_ending = False
        self._collection_paused = False
        self._temporary_storage = False
        self._tray_notice_shown = False
        self.tray = None
        self.close_to_tray = True
        self.setWindowIcon(app_icon())
        self.setup_ui()

        self._init_started_at = time.monotonic()

        def step(label, index):
            if splash is not None:
                splash.set_step(label, index)

        # Production prepares storage before constructing the window.
        if prepared_startup is None:
            prepared_startup=startup.prepare()
        self._temporary_storage=prepared_startup.temporary
        if self._temporary_storage:
            self.setWindowTitle(f'{APP_NAME} — {APP_VERSION} — STOCKAGE DE SESSION')
        self.load_preferences()
        self.load_workspace()
        sources.EXCLUSIONS=prepared_startup.rules
        self._idle_minutes=prepared_startup.idle_minutes
        self.load_chrome_settings(prepared_startup)
        step("Base de données prête", 1)
        step("Règles de confidentialité chargées", 2)
        # Do not perform source scans or historical SQL on the GUI thread.
        self.history_loading(clear=True)
        step("Interface historique préparée", 3)

        self.watcher = QFileSystemWatcher(self)
        dirs = prepared_startup.watched_directories
        if dirs:
            self.watcher.addPaths(list(dirs))
        self.watcher.directoryChanged.connect(self.on_fs_change)
        self.scan_debounce = QTimer(self)
        self.scan_debounce.setSingleShot(True)
        self.scan_debounce.timeout.connect(self.scan_recent_changed)

        self.safety_timer = QTimer(self)
        self.safety_timer.timeout.connect(self.full_rescan)
        self.safety_timer.start(90_000)

        self.live_timer = QTimer(self)
        self.live_timer.timeout.connect(self.poll_live)
        step("Collecteurs préparés", 4)
        self.status.setText("Démarrage : première lecture et collecte en arrière-plan.")
        self.setup_tray()
        self.tray_timer = QTimer(self)
        self.tray_timer.timeout.connect(self.ensure_tray_available)
        self.tray_timer.start(3000)
        self.view_timer = QTimer(self)
        self.view_timer.timeout.connect(self.refresh_automatic)
        self.view_timer.start(5_000)  # expiration des traces récentes même sans nouvelles entrées
        step("Interface prête ; collecte à venir", 5)
        self._init_elapsed = time.monotonic() - self._init_started_at

    def closeEvent(self, event):
        # Qt base defines closeEvent: explicitly dispatch the lifecycle controller.
        CollectionMixin.handle_close_event(self, event)

    def showEvent(self,event):
        super().showEvent(event)
        if self._liquid_prepared and not self._liquid_shown:
            self._liquid_shown=True
            self.apply_appearance()
        elif getattr(self,'_native_glass_status','') in ('smooth','smooth_fallback','requested','opaque_rounded'):
            self._refresh_smooth_corners()

    def _refresh_smooth_corners(self):
        status=getattr(self,'_native_glass_status','')
        if status in ('smooth','smooth_fallback','requested','opaque_rounded'):
            liquid_glass.sync_rounding(self,enabled=True)
            if status=='requested' and not liquid_glass.sync_native_rounding(self,enabled=True):
                # Refused resizing: fall back to the proven transparent mode.
                if liquid_glass.stop_native_blur(self,self._glass.tint):
                    self._native_glass_status='smooth_fallback'
                else:
                    self._native_glass_status='failed'
                self.sync_glass_controls()

    def resizeEvent(self,event):
        super().resizeEvent(event)
        self._refresh_smooth_corners()

    def changeEvent(self,event):
        super().changeEvent(event)
        from PySide6.QtCore import QEvent
        if event.type() in (QEvent.Type.WindowStateChange,
                            getattr(QEvent.Type,'DevicePixelRatioChange',None)):
            self._refresh_smooth_corners()

    def attach_worker(self):
        """Writer owns no COM apartment; COM is isolated in read-only lanes."""
        self._worker = SerialWorker(logger=sources.logger)
        self._chrome_reader = ReadOnlyWorker(logger=sources.logger)
        self._process_reader = ReadOnlyWorker(logger=sources.logger)
        self._history_reader = HistoryReader(annex.history_query_with_facets())
        self._analytics_reader = LatestReader(analytics.query_view)
        self._reference_reader = ReferenceGroup()
        self._manual_reader = ManualReader()
        self.worker_timer = QTimer(self)
        self.worker_timer.timeout.connect(self.process_worker)
        self.worker_timer.start(polling.ACTIVE_MS)
        self.chrome_timer = QTimer(self)
        self.chrome_timer.timeout.connect(self.maybe_sync_chrome)
        self.chrome_timer.start(1000)
        self.vlc_timer = QTimer(self)
        self.vlc_timer.timeout.connect(self.maybe_sync_vlc)
        self.vlc_timer.start(1000)
        self.refresh_table()
        if self.current_view in self.analytics_pages:
            self.analytics_pages[self.current_view].refresh()
        if self._auto_journal and not self._temporary_storage:
            self.start_live_authorized()



    # ------------------------------------------------------------------
    # Construction de l'interface
    # ------------------------------------------------------------------

    def setup_ui(self):
        self.setObjectName("OrbitWindow")
        root = QWidget(); root.setObjectName("OrbitRoot")
        self.setCentralWidget(root)
        grip=None
        if self._liquid_prepared:
            self.setProperty('orbitRounded',True)
            root.setAttribute(Qt.WidgetAttribute.WA_StyledBackground,True)
            outer=QVBoxLayout(root); outer.setContentsMargins(6,6,6,6); outer.setSpacing(0)
            grip=liquid_glass.add_titlebar(self,outer)
            body=QWidget(); body.setObjectName('LiquidBody'); outer.addWidget(body,1)
            layout=QHBoxLayout(body)
        else:
            layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        side = QFrame()
        side.setObjectName("Sidebar")
        self._sidebar_frame = side
        self._sidebar_collapsed = False
        self._sidebar_animating = False
        side.setMinimumWidth(0)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(14, 12, 14, 12)
        sl.setSpacing(4)
        self._sidebar_layout = sl
        self.brand_label = QLabel(); self.brand_label.setObjectName("BrandWordmark")
        self.brand_label.setAlignment(Qt.AlignLeft)
        set_wordmark(self.brand_label)
        sl.addWidget(self.brand_label)
        sub = QLabel(BRAND_SUBTITLE)
        sub.setObjectName('BrandSubtitle')
        sub.setWordWrap(True)
        sub.setAlignment(Qt.AlignLeft)
        self._sidebar_subtitle = sub
        sl.addWidget(sub)
        sl.addSpacing(14)
        sec = QLabel("ESPACE DE TRAVAIL")
        sec.setObjectName("Section")
        self._sidebar_section = sec
        sl.addWidget(sec)

        self.nav_buttons = {}
        self._nav_layout = QVBoxLayout()
        self._nav_layout.setSpacing(4)
        sl.addLayout(self._nav_layout)
        self._nav_start = 0
        self._secondary_button = QPushButton('Autres  ▸')
        self._secondary_button.setObjectName('SidebarGroup')
        self._secondary_button.setCheckable(True)
        self._secondary_open = False
        self._secondary_button.clicked.connect(self.toggle_secondary_navigation)
        self._secondary_panel = QWidget()
        self._secondary_panel.setObjectName("SidebarSecondary")
        self._secondary_layout = QVBoxLayout(self._secondary_panel)
        self._secondary_layout.setContentsMargins(10, 0, 0, 0)
        self._secondary_layout.setSpacing(3)
        for label, cat in NAV_ITEMS:
            btn = NavButton(sidebar_label(label, cat), cat, self)
            btn.setAccessibleName(label)
            btn.setObjectName("SidebarNav")
            btn.setCheckable(True)
            btn.clicked.connect(lambda checked, c=cat: self.set_nav(c))
            (self._secondary_layout if cat in SECONDARY else self._nav_layout).addWidget(btn)
            self.nav_buttons[cat] = btn
        self._nav_layout.addWidget(self._secondary_button)
        self._nav_layout.addWidget(self._secondary_panel)
        self._secondary_panel.setVisible(False)
        self.nav_buttons["Tout"].setChecked(True)
        settings_nav = QPushButton("Paramètres")
        settings_nav.setToolTip("Paramètres · Navigation personnalisable : afficher les onglets masqués, dont Internet et Fichiers.")
        settings_nav.setObjectName("SidebarNav")
        settings_nav.setCheckable(True)
        settings_nav.clicked.connect(lambda *_: self.set_nav("settings"))
        sl.addWidget(settings_nav)
        self.nav_buttons["settings"] = settings_nav

        import_button = QPushButton("Imports…")
        import_menu = QMenu(import_button)
        import_menu.addAction('Importer Chrome…').triggered.connect(lambda: self.import_details('web'))
        import_menu.addAction('Synchronisation Chrome…').triggered.connect(self.configure_chrome_sync)
        import_menu.addAction('Importer Steam…').triggered.connect(lambda: self.import_details('games'))
        import_menu.addAction('Importer VLC…').triggered.connect(lambda: self.import_details('media'))
        import_menu.addSeparator()
        import_menu.addAction('Importer les signaux System…').triggered.connect(self.import_system_events)
        import_menu.addAction('Aperçu du journal système…').triggered.connect(lambda: self.show_system_preview(False))
        import_menu.addAction('Aperçu d’un EVTX local…').triggered.connect(lambda: self.show_system_preview(True))
        import_menu.addSeparator()
        import_menu.addAction('Aperçu UserAssist (compte courant)…').triggered.connect(self.explorer_userassist)
        import_menu.addAction('Aperçu Jump List (copie locale)…').triggered.connect(self.explorer_jump_list)
        import_menu.addAction('Explorer un dossier local…').triggered.connect(self.explorer_folder)
        import_menu.addAction('Aperçu Edge hors ligne…').triggered.connect(lambda: self.explorer_browser('Edge'))
        import_menu.addAction('Aperçu Firefox hors ligne…').triggered.connect(lambda: self.explorer_browser('Firefox'))
        import_menu.addAction('Importer Edge hors ligne…').triggered.connect(lambda: self.explorer_browser('Edge',persist=True))
        import_menu.addAction('Importer Firefox hors ligne…').triggered.connect(lambda: self.explorer_browser('Firefox',persist=True))
        import_menu.addAction('Instantané matériel…').triggered.connect(self.explorer_hardware)
        import_button.setMenu(import_menu)
        self._settings_import_button = import_button
        self.chrome_status = QLabel("Chrome : Manuel")
        self.chrome_status.setWordWrap(True)
        self.chrome_status.setObjectName("Subtle")


        diagnostics = QPushButton("Diagnostics")
        diagnostics.setObjectName("Nav")
        diagnostics.clicked.connect(self.show_diagnostics)
        self._settings_diagnostics = diagnostics
        self.live_button = QPushButton("Démarrer le journal")
        self.live_button.setToolTip("Collecte volontaire ; démarrage à l’ouverture configurable dans Paramètres")
        self.live_button.clicked.connect(self.toggle_live)

        self.collection_pause_button = QPushButton('Suspendre la collecte')
        self.collection_pause_button.clicked.connect(self.toggle_collection_pause)

        privacy_button = QPushButton('Confidentialité…')
        privacy_menu = QMenu(privacy_button)
        privacy_menu.addAction('Exclusions locales').triggered.connect(self.edit_exclusions)
        privacy_menu.addAction('Réduire les anciennes URL Chrome').triggered.connect(self.redact_chrome)
        privacy_menu.addAction('Oublier un domaine Chrome…').triggered.connect(self.forget_chrome_domain)
        privacy_menu.addAction('Désactiver et effacer Chrome…').triggered.connect(self.disable_forget_chrome)
        privacy_menu.addAction('Copies temporaires Chrome…').triggered.connect(self.cleanup_chrome_temps)
        privacy_menu.addAction('Ce que O.R.B.I.T. enregistre').triggered.connect(self.show_privacy)
        privacy_button.setMenu(privacy_menu)
        self._settings_privacy_button = privacy_button
        self.tray_hint = QLabel("Croix / Alt+F4 : zone de notification")
        self.tray_hint.setObjectName("Subtle")
        self.tray_hint.setWordWrap(True)


        note = QLabel("Sources et limites : voir Diagnostics. Une trace n’est pas toujours une preuve d’ouverture.")
        note.setObjectName("Subtle")
        note.setWordWrap(True)
        self._settings_limits = note
        sl.addStretch()
        self._sidebar_toggle = QPushButton('«  Rétracter')
        self._sidebar_toggle.setObjectName('SidebarGroup')
        self._sidebar_toggle.clicked.connect(self.toggle_sidebar)
        sl.addWidget(self._sidebar_toggle)
        scroll = QScrollArea()
        scroll.setObjectName("SidebarScroll")
        scroll.viewport().setObjectName("SidebarViewport")
        scroll.setWidgetResizable(True)
        self._sidebar_scroll = scroll
        scroll.setFixedWidth(232)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(side)
        layout.addWidget(scroll)

        main = QWidget(); main.setObjectName("HistoryPage")
        ml = QVBoxLayout(main)
        ml.setContentsMargins(16, 12, 16, 10)
        ml.setSpacing(7)

        top = QHBoxLayout()
        heading = QVBoxLayout()
        title = QLabel("Historique d'activité")
        title.setStyleSheet("font-size: 19pt; font-weight: 700;")
        subtitle = QLabel("Références Windows et journal local.")
        subtitle.setObjectName("Subtle")
        heading.addWidget(title)
        heading.addWidget(subtitle)
        heading.setSpacing(1)
        top.addLayout(heading)
        top.addStretch()
        refresh = QPushButton("↻  Actualiser")
        refresh.setObjectName("Primary")
        refresh.clicked.connect(self.manual_refresh)
        top.addWidget(refresh)
        export = self.export_button = QPushButton("Exporter")
        export.setToolTip("Exporte toutes les traces correspondant aux filtres, même hors de la page actuelle.")
        export.clicked.connect(self.export_csv)
        top.addWidget(export)
        commands = QPushButton('Commandes · Ctrl+K')
        commands.clicked.connect(self.show_command_palette)
        top.addWidget(commands)
        ml.addLayout(top)

        stats = QHBoxLayout()
        self.stat_total = self.stat_card("TRACES FILTRÉES", "0")
        self.stat_today = self.stat_card("TRACES DATÉES AUJ.", "0")
        self.stat_sources = self.stat_card("JOURNAL DIRECT", "EN PAUSE")
        stats.addWidget(self.stat_total[0])
        stats.addWidget(self.stat_today[0])
        stats.addWidget(self.stat_sources[0])
        ml.addLayout(stats)

        controls = QHBoxLayout()
        self.search = QLineEdit(); self.search.setObjectName("HistorySearch")
        self.search.setPlaceholderText("Rechercher un nom, chemin, source ou remarque…")
        self.search_timer = QTimer(self)
        self.search_timer.setSingleShot(True)
        self.search_timer.timeout.connect(self.filters_changed)
        self.search.textChanged.connect(self.on_search)
        controls.addWidget(self.search, 1)
        self.period = QComboBox()
        self.period.addItems(["Tout", "Aujourd'hui", "Hier", "7 derniers jours", "30 derniers jours", history.UNKNOWN_DATE, "Personnalisée"])
        self.period.setToolTip('Période de datation des traces ; s’applique au périmètre choisi ci-dessous.')
        filter_button=QPushButton("Filtres ▾"); filter_button.clicked.connect(self.toggle_filters); controls.addWidget(filter_button)
        reset = QPushButton("Réinitialiser")
        reset.clicked.connect(self.reset_filters)
        controls.addWidget(reset)
        ml.addLayout(controls)

        self._advanced_filters=QWidget(); self._advanced_filters.setObjectName('LiquidGlassContainer')
        advanced_layout = QVBoxLayout(self._advanced_filters)
        advanced_layout.setContentsMargins(0,0,0,0)
        advanced = QHBoxLayout()
        advanced_layout.addLayout(advanced)
        self.source_filter = QComboBox()
        self.source_filter.addItems(["Tout", sources.SRC_RECENT_LNK, sources.SRC_RECENTDOCS, sources.SRC_JUMPLIST, live.SOURCE, *details.IMPORT_SOURCES])
        self.reliability_filter = QComboBox()
        self.reliability_filter.addItems(["Tout", sources.REL_HIGH, sources.REL_MEDIUM, sources.REL_LOW])
        self.scope_filter = QComboBox()
        self.scope_filter.addItems(list(SCOPE_LABELS))
        self.scope_filter.setToolTip("Les archives comprennent les traces de deux heures ou plus, celles sans date et les traces archivées manuellement. Aucune trace n’est déplacée ou effacée.")
        advanced.addWidget(QLabel('Périmètre'))
        advanced.addWidget(self.scope_filter, 2)
        advanced.addWidget(QLabel('Dates'))
        advanced.addWidget(self.period, 1)
        advanced.addWidget(QLabel("Source"))
        advanced.addWidget(self.source_filter, 1)
        advanced.addWidget(QLabel("Fiabilité"))
        advanced.addWidget(self.reliability_filter, 1)
        extra_filters=QHBoxLayout()
        self.application_filter=QComboBox(); self.application_filter.addItems(['Tout'])
        self.event_filter=QComboBox(); self.event_filter.addItems(['Tout'])
        extra_filters.addWidget(QLabel('Application')); extra_filters.addWidget(self.application_filter,1)
        extra_filters.addWidget(QLabel('Événement')); extra_filters.addWidget(self.event_filter,1)
        advanced_layout.addLayout(extra_filters)
        for combo in (self.scope_filter,self.period,self.source_filter,self.reliability_filter,self.application_filter,self.event_filter):
            combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(8)
        ml.addWidget(self._advanced_filters)
        self._advanced_filters.hide()
        chip_line=QHBoxLayout(); self._filter_chips={}
        for key,combo in [('scope',self.scope_filter),('period',self.period),('source',self.source_filter),('reliability',self.reliability_filter),('application',self.application_filter),('event',self.event_filter)]:
            chip=QPushButton(''); chip.setToolTip('Modifier le périmètre' if key=='scope' else 'Retirer ce filtre')
            if key=='scope': chip.clicked.connect(self.show_scope_menu)
            else: chip.clicked.connect(lambda checked=False,c=combo:c.setCurrentIndex(0))
            chip_line.addWidget(chip); self._filter_chips[key]=chip
        self._range_chip=QPushButton(''); self._range_chip.clicked.connect(self.clear_timed_range); chip_line.addWidget(self._range_chip)
        chip_line.addStretch(); ml.addLayout(chip_line); self.update_filter_chips()
        favorites_button=QPushButton('Favoris'); favorites_button.clicked.connect(self.load_favorite_chips); controls.addWidget(favorites_button)
        self._favorites_panel=QWidget(); self._favorites_panel.setObjectName('LiquidGlassContainer'); self._favorites_layout=QHBoxLayout(self._favorites_panel); self._favorites_layout.setContentsMargins(0,0,0,0); self._favorites_panel.hide(); ml.addWidget(self._favorites_panel)

        self.date_panel = QWidget(); self.date_panel.setObjectName('LiquidGlassContainer')
        dates = QHBoxLayout(self.date_panel)
        dates.setContentsMargins(0, 0, 0, 0)
        self.start_date = QDateEdit()
        self.end_date = QDateEdit()
        for field in (self.start_date, self.end_date):
            field.setCalendarPopup(True)
            field.setDisplayFormat("dd/MM/yyyy")
            field.setDateRange(QDate(1970, 1, 1), QDate(9998, 12, 31))
            field.setDate(QDate.currentDate())
        self.start_date.setDate(QDate.currentDate().addDays(-6))
        dates.addWidget(QLabel("Du"))
        dates.addWidget(self.start_date)
        dates.addWidget(QLabel("au"))
        dates.addWidget(self.end_date)
        dates.addStretch()
        self.date_panel.hide()
        ml.addWidget(self.date_panel)
        self.period.currentTextChanged.connect(self.period_changed_annex)
        self.scope_filter.currentTextChanged.connect(self.scope_changed)
        self.source_filter.currentTextChanged.connect(self.filters_changed)
        self.reliability_filter.currentTextChanged.connect(self.filters_changed)
        self.application_filter.currentTextChanged.connect(self.filters_changed)
        self.event_filter.currentTextChanged.connect(self.filters_changed)
        self.start_date.dateChanged.connect(self.filters_changed)
        self.end_date.dateChanged.connect(self.filters_changed)

        self.tree = QTreeWidget(); self.tree.setObjectName("HistoryTree")
        self.tree.viewport().setObjectName("HistoryViewport")
        self.tree.setColumnCount(6)
        self.tree.setHeaderLabels(["HEURE", "ÉLÉMENT", "CHEMIN ENREGISTRÉ", "CATÉGORIE", "SOURCE", "FIABILITÉ ⓘ"])
        header = self.tree.header()
        header.viewport().setObjectName("HistoryHeaderViewport")
        header.setSectionResizeMode(QHeaderView.Interactive)
        header.setStretchLastSection(False)
        header.setMinimumSectionSize(65)
        for index, width in enumerate((118, 190, 260, 185, 210, 100)):
            self.tree.setColumnWidth(index, width)
        header.setToolTip("Glisser les séparateurs pour régler les colonnes. Fiabilité : une trace peut être une observation, une déclaration ou une référence indirecte, pas une preuve d’ouverture.")
        header.sectionHandleDoubleClicked.connect(self.tree.resizeColumnToContents)
        self.tree.setAlternatingRowColors(True)
        self.tree.setUniformRowHeights(True)
        self.tree.verticalScrollBar().valueChanged.connect(self.mark_history_interaction)
        self.tree.setRootIsDecorated(True)
        self.tree.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tree.itemDoubleClicked.connect(self.show_details)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self.context_menu)
        self._selection_actions=QWidget(); self._selection_actions.setObjectName('LiquidGlassContainer'); actions=QHBoxLayout(self._selection_actions); actions.setContentsMargins(0,0,0,0)
        for text,callback in [('Détails',lambda:self.show_details(self.tree.currentItem())),('Archiver',lambda:self.archive_selected()),('Désarchiver',lambda:self.restore_selected_archive()),('Emplacement',self.selected_location_annex),('Exporter la sélection',self.export_selected_annex)]:
            button=QPushButton(text); button.clicked.connect(callback); actions.addWidget(button)
        actions.addStretch(); ml.addWidget(self._selection_actions); self._selection_actions.hide()
        self.tree.itemSelectionChanged.connect(self.update_selection_actions)
        ml.addWidget(self.build_inspector(), 1)

        paging = QHBoxLayout()
        self.prev_page = QPushButton("‹ Précédent")
        self.next_page = QPushButton("Suivant ›")
        self.page_label = QLabel("Page 1 / 1")
        self.prev_page.clicked.connect(lambda: self.change_page(-1))
        self.next_page.clicked.connect(lambda: self.change_page(1))
        self.pause_view = QPushButton("Figer l’affichage")
        self.pause_view.setCheckable(True)
        self.pause_view.setToolTip("Fige la liste sans interrompre le journal ni les collectes Windows.")
        self.pause_view.toggled.connect(self.set_view_paused)
        paging.addWidget(self.pause_view)
        paging.addStretch()
        paging.addWidget(self.prev_page)
        paging.addWidget(self.page_label)
        paging.addWidget(self.next_page)
        ml.addLayout(paging)
        status_surface=QWidget(); status_surface.setObjectName("HistoryStatusSurface")
        bottom = QHBoxLayout(status_surface); bottom.setContentsMargins(0,0,0,0)
        self.status = QLabel("Initialisation…")
        self.status.setObjectName("Subtle")
        self.status.setWordWrap(True)
        bottom.addWidget(self.status, 1)
        self.count_label = QLabel("")
        self.count_label.setObjectName("Subtle")
        bottom.addWidget(self.count_label)
        ml.addWidget(status_surface)
        self.pages = QStackedWidget()
        self.pages.setObjectName("MainPages")
        self.pages.addWidget(main)
        self.process_page = self.build_process_page(); self.process_page.setObjectName('LiquidAuxPage')
        self.pages.addWidget(self.process_page)
        self.history_page = main
        self.analytics_pages = {key: AnalyticsPage(key, self.open_day_history, self.request_analysis) for key in ("stats", "timeline", "calendar")}
        self.build_stats_annex(self.analytics_pages['stats'])
        self.analytics_pages['stats'].day.dateChanged.connect(lambda *_: self._annex_summary.hide())
        self.analytics_pages['timeline'].graph.range_selected=self.open_timed_history
        reconstruction=QPushButton('Reconstruire une journée…'); reconstruction.clicked.connect(lambda:self.explorer_day()); self.analytics_pages['timeline'].layout().insertWidget(2,reconstruction)
        comparison=QPushButton('Comparer deux journées…'); comparison.clicked.connect(self.explorer_compare_days); self.analytics_pages['timeline'].layout().insertWidget(3,comparison)
        for page in self.analytics_pages.values():
            page.setObjectName('LiquidAuxPage'); self.pages.addWidget(page)
        self.workspace_page = self.build_workspace_page(NAV_ITEMS)
        self.pages.addWidget(self.workspace_page)
        workspace=QWidget(); workspace.setObjectName('LiquidWorkspace'); workspace_layout=QVBoxLayout(workspace); workspace_layout.setContentsMargins(0,0,0,0); workspace_layout.setSpacing(0)
        workspace_layout.addWidget(self.pages,1); workspace_layout.addWidget(self.build_annex_toast()); layout.addWidget(workspace,1)
        if grip is not None:
            resize_strip=QWidget(); resize_strip.setObjectName('LiquidResizeStrip'); resize_row=QHBoxLayout(resize_strip); resize_row.setContentsMargins(0,0,2,2); resize_row.addStretch(); resize_row.addWidget(grip); outer.addWidget(resize_strip)
            from orbit.ui.window_resize import install_resize_handles
            self._resize_handles=install_resize_handles(self,root)
        self.install_annex_shortcuts()





    def stat_card(self, label, value):
        card = QFrame()
        card.setObjectName("StatCard")
        l = QHBoxLayout(card)
        l.setContentsMargins(10, 5, 10, 5)
        l.setSpacing(8)
        a = QLabel(label)
        a.setObjectName("Section")
        b = QLabel(value)
        b.setObjectName("StatValue")
        l.addWidget(a)
        l.addStretch()
        l.addWidget(b)
        return card, b

    # ------------------------------------------------------------------
    # Filtres et recherche
    # ------------------------------------------------------------------


    def load_preferences(self):
        try:
            config = preferences.settings()
            self.close_to_tray = config.value("window/close_to_tray", True, type=bool)
            width=config.value('annex/inspector_width',350)
            if isinstance(width,(int,str)):
                try: self._inspector_width=max(240,min(600,int(width)))
                except ValueError: pass
            state = config.value("window/columns")
            if state is not None:
                self.tree.header().restoreState(state)
        except Exception:
            sources.logger.exception("Lecture des préférences d’interface impossible")

    def restore_window_geometry(self):
        try:
            state = preferences.settings().value("window/geometry")
            if state is not None:
                self.restoreGeometry(state)
        except Exception:
            sources.logger.exception("Restauration de la fenêtre impossible")

    def save_preferences(self):
        try:
            config = preferences.settings()
            config.setValue("window/geometry", self.saveGeometry())
            config.setValue("window/columns", self.tree.header().saveState())
            config.setValue("window/close_to_tray", self.close_to_tray)
            config.setValue("annex/inspector_width", getattr(self,"_inspector_width",350))
            config.sync()
        except Exception:
            sources.logger.exception("Enregistrement des préférences impossible")

    # ------------------------------------------------------------------
    # Surveillance (QFileSystemWatcher + filet de sécurité périodique)
    # ------------------------------------------------------------------

    def on_fs_change(self, _path):
        if not self._collection_paused:
            self.scan_debounce.start(2000)

    def scan_recent_changed(self):
        if self._collection_paused:
            return
        if self._worker is not None:
            self.request_scan("recent")
            return
        added = self.collector.scan_one(sources.scan_recent_lnk)
        if added:
            self.refresh_automatic()
        self.update_scan_status(added)

    def full_rescan(self):
        self.scan_debounce.stop()
        if self._collection_paused:
            return
        if self._worker is not None:
            self.request_scan("all")
            return
        added = self.collector.scan_all()
        self.refresh_automatic()
        self.update_scan_status(added)

    def manual_refresh(self):
        self.scan_debounce.stop()
        if self._collection_paused:
            self.refresh_table()
            return
        if self._worker is not None:
            self.status.setText('Actualisation des sources en arrière-plan…')
            self.request_scan("manual")
            return
        added = self.collector.scan_all()
        self.refresh_table()
        self.update_scan_status(added)

    # ------------------------------------------------------------------
    # Actions sur une entrée sélectionnée
    # ------------------------------------------------------------------



def choose_startup_storage(parent, error):
    """Owner thread only; validate selected paths in the startup worker."""
    while True:
        dialog=QMessageBox(parent)
        dialog.setWindowTitle('Stockage indisponible')
        dialog.setText(str(error)+'\nLa configuration existante ne sera pas remplacée.')
        retry=dialog.addButton('Réessayer',QMessageBox.ActionRole)
        select=dialog.addButton('Ouvrir une base existante (session)',QMessageBox.ActionRole)
        default=dialog.addButton('Base locale par défaut (session)',QMessageBox.ActionRole)
        dialog.addButton(QMessageBox.Cancel)
        dialog.exec()
        choice=dialog.clickedButton()
        if choice==retry: return None
        if choice==select:
            path,_=QFileDialog.getOpenFileName(parent,'Choisir une base activity.db','','Base SQLite (*.db)')
            if path: return startup.Selection(Path(path))
        elif choice==default:
            if QMessageBox.question(parent,'Stockage temporaire','Utiliser la base locale, qui peut être vide ou différente ? Les traces ne seront pas fusionnées automatiquement.',QMessageBox.Yes|QMessageBox.No,QMessageBox.No)==QMessageBox.Yes:
                return startup.Selection()
        else:
            raise RuntimeError('Démarrage annulé : stockage inchangé.')


def main():
    if os.name != "nt":
        print("Cette application est conçue pour Windows 10/11.")
        return
    # Identité explicite pour l'icône de la barre des tâches Windows.
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ORBIT.ActivityExplorer")
    except Exception:
        sources.logger.debug("AppUserModelID indisponible", exc_info=True)
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setWindowIcon(app_icon())
    app.setStyle("Fusion")
    theme.apply(app,theme.Appearance())
    app.setFont(QFont("Segoe UI", 10))
    try:
        storage.DATA_DIR.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        QMessageBox.critical(None, "O.R.B.I.T. — Démarrage impossible", f"Dossier de données inaccessible : {exc}")
        return 1
    lock = QLockFile(preferences.instance_lock_path())
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        QMessageBox.information(None, "O.R.B.I.T. — Instance unique",
            "Une autre instance utilise déjà le verrou, ou le dossier de données n’est pas accessible.\n"
            "Si O.R.B.I.T. est déjà ouvert, restaurez-le depuis la zone de notification près de l’horloge.")
        return 1
    app.aboutToQuit.connect(lock.unlock)

    app.setQuitOnLastWindowClosed(False)
    splash = SplashScreen()
    splash.startup_active=True
    splash.show()
    app.processEvents()  # force l'affichage immédiat avant le travail lourd

    # Only the splash is visible during migration; keep the instance lock.
    boot=SerialWorker(lazy=True,logger=sources.logger)
    timer=QTimer(app)
    timer.setInterval(100)
    launched=time.monotonic()
    window=None

    def fail(exc):
        sources.logger.error('Échec du démarrage : %s',type(exc).__name__)
        timer.stop()
        boot.close(timeout=.2)
        splash.startup_active=False
        splash.close()
        QMessageBox.critical(None,'O.R.B.I.T. — Démarrage impossible',
                             f'{exc}\n\nLes données existantes n’ont pas été effacées.')
        app.exit(1)

    def begin(selection=None):
        splash.set_step('Contrôle du stockage et des règles locales…',0)
        try:
            if not boot.submit('initialisation locale',lambda:startup.prepare(selection)):
                raise RuntimeError('Initialisation déjà en cours.')
        except Exception as exc:
            fail(exc); return
        timer.start()

    def poll_startup():
        nonlocal window
        result=boot.poll()
        if result is None: return
        timer.stop()
        if result.error is not None:
            if isinstance(result.error,startup.StorageUnavailable):
                try:
                    selection=choose_startup_storage(None,result.error)
                except Exception as exc:
                    fail(exc); return
                begin(selection)
            else:
                fail(result.error)
            return
        boot.close(timeout=.2)
        try:
            window=MainWindow(splash=splash,prepared_startup=result.value)
            screen=app.primaryScreen()
            if screen:
                area=screen.availableGeometry()
                width=min(1380,int(area.width()*.85))
                height=min(790,int(area.height()*.85))
                window.setMinimumSize(min(960,width),min(600,height))
                window.resize(width,height)
                window.move(area.x()+(area.width()-width)//2,area.y()+(area.height()-height)//2)
            window.restore_window_geometry()
            window.attach_worker()
            app.commitDataRequest.connect(window.session_ending)
        except Exception as exc:
            fail(exc); return
        def reveal():
            window.show()
            splash.startup_active=False
            splash.close()
            app.setQuitOnLastWindowClosed(True)
            window.request_scan('manual')
        remaining=max(0,int(MIN_SPLASH_MS-(time.monotonic()-launched)*1000))
        QTimer.singleShot(remaining,lambda:splash.fade_out(reveal))

    timer.timeout.connect(poll_startup)
    QTimer.singleShot(0,begin)

    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
