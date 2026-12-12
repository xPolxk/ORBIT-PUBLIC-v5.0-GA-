"""Local workspace preferences; visibility is independent of collection consent."""
import os
from dataclasses import replace
from pathlib import Path
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea, QMessageBox, QFileDialog, QComboBox, QInputDialog, QApplication, QGraphicsOpacityEffect, QSlider
from orbit.ui import preferences, theme, responsiveness, liquid_glass
from orbit.collectors import sources, details
from orbit.core import storage
from orbit.ui.navigation import nav_icon, sidebar_label, ORDER_KEY, normalized_order, moved_order, grouped_order, nav_group, SECONDARY, DEFAULT_HIDDEN, NavButton
from orbit.ui.branding import set_wordmark, ASSETS
from orbit.ui.navigation_model import sidebar_tooltip
from PySide6.QtCore import Qt, QRectF, QVariantAnimation, QEasingCurve, QTimer
from PySide6.QtGui import QPainter, QColor, QPen, QIcon, QPixmap

AUTO_KEY = 'collection/start_on_open_v1'
VLC_KEY = 'collection/vlc_recent_v1'
STEAM_KEY = 'collection/steam_library_v1'
SIDEBAR_KEY = 'workspace/sidebar_collapsed_v1'
HIDDEN_KEY = 'workspace/hidden_tabs'


def enabled(config, key):
    # Only an explicit versioned marker grants consent; malformed values fail closed.
    value = config.value(key, '')
    return isinstance(value, str) and value == 'accepted-v1' and config.status() == QSettings.Status.NoError


def journal_on_open(config):
    # New installs and prior unset preference default to on. Explicit off and
    # malformed/error states never grant consent to a disabled journal.
    value = config.value(AUTO_KEY, 'accepted-v1')
    return isinstance(value, str) and value == 'accepted-v1' and config.status() == QSettings.Status.NoError


def hidden_tabs(config, keys):
    raw = config.value(HIDDEN_KEY, ','.join(sorted(DEFAULT_HIDDEN)))
    return set(raw.split(',')) & set(keys) if isinstance(raw, str) else set()


class ToggleButton(QPushButton):
    """Keyboard-accessible QPushButton with a compact Windows-style switch."""
    def paintEvent(self, event):
        painter=QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        c=theme.current(); checked=self.isChecked(); active=self.isEnabled()
        track=QRectF(self.width()-48, (self.height()-22)/2, 44, 22)
        pen=QPen(QColor(c['focus'] if self.hasFocus() else c['border'])); pen.setWidthF(2.0 if self.hasFocus() else 1.0); painter.setPen(pen)
        painter.setBrush(QColor(c['accent'] if checked and active else c['disabled']))
        painter.drawRoundedRect(track,11,11)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(c['on_accent'] if checked and active else c['subtle']))
        painter.drawEllipse(QRectF(track.x()+(24 if checked else 4),track.y()+4,14,14))
        painter.setPen(QColor(c['text'] if active else c['disabled_text']))
        painter.drawText(QRectF(0,0,self.width()-54,self.height()),Qt.AlignRight | Qt.AlignVCenter,self.text())
        painter.end()



def persist(config, key, value):
    config.setValue(key, value)
    config.sync()
    if config.status() != QSettings.Status.NoError:
        raise OSError('Préférences non enregistrées.')


def vlc_path():
    roaming = os.environ.get('APPDATA')
    return Path(roaming)/'vlc'/'vlc-qt-interface.ini' if roaming and Path(roaming).is_absolute() else None


def steam_setting(config):
    raw=config.value(STEAM_KEY,'')
    if config.status()!=QSettings.Status.NoError or not isinstance(raw,str) or not raw.startswith('accepted-v1:'):
        return None
    value=raw[len('accepted-v1:'):]
    if '\x00' in value or len(value)>32767: return None
    path=Path(value)
    if not path.is_absolute() or path.name.casefold()!='steamapps' or not sources.local_path_candidate(path):
        return None
    return path


class WorkspaceMixin:
    def build_workspace_page(self, items):
        self._workspace_items = dict((key, label) for label, key in items)
        self._hidden_tabs = set()
        self._nav_order = grouped_order(self._workspace_items)
        self._auto_journal = False
        self._vlc_auto = False
        self._vlc_next = 0.0
        self._steam_path = None
        self._steam_next = 0.0
        self._reference_reader = None
        self._workspace_active = 'Tout'
        content = QWidget(); content.setObjectName('LiquidSettingsContent'); layout = QVBoxLayout(content)
        heading = QLabel('Paramètres'); heading.setObjectName('Brand'); layout.addWidget(heading)
        note = QLabel('Personnalise ton espace. Masquer un onglet ne supprime aucune trace et ne désactive aucune collecte.'); note.setWordWrap(True); note.setObjectName('Subtle'); layout.addWidget(note)
        root_layout=layout
        def section(title, opened=True):
            header=QPushButton(title+'  ▾'); header.setObjectName('GroupHeader'); header.setCheckable(True); header.setChecked(opened)
            body=QWidget(); body.setObjectName('LiquidSettingsSection'); body_layout=QVBoxLayout(body); body_layout.setContentsMargins(0,2,0,10); body_layout.setSpacing(3)
            def toggle(checked):
                body.setVisible(checked); header.setText(title+('  ▾' if checked else '  ▸'))
            header.clicked.connect(toggle); root_layout.addWidget(header); root_layout.addWidget(body); toggle(opened)
            return body_layout
        def action(label, description, button):
            row=QWidget(); row.setObjectName('SettingRow')
            line=QHBoxLayout(row); line.setContentsMargins(14,9,14,9); line.setSpacing(16)
            text=QVBoxLayout(); text.setSpacing(3)
            title=QLabel(label); title.setObjectName('SettingTitle'); title.setWordWrap(True); text.addWidget(title)
            if description:
                detail=QLabel(description); detail.setObjectName('Subtle'); detail.setWordWrap(True); text.addWidget(detail)
            line.addLayout(text,1)
            button.setObjectName('SettingAction'); button.setAccessibleName(label); button.setMinimumWidth(126)
            line.addWidget(button,0,Qt.AlignVCenter); layout.addWidget(row)
            return button
        def command(label, description, caption, callback):
            button=QPushButton(caption); button.clicked.connect(callback)
            return action(label,description,button)
        def switch(label, description, callback, nav_key=None):
            row = QWidget(); row.setObjectName('SettingRow')
            line = QHBoxLayout(row); line.setContentsMargins(14,9,14,9); line.setSpacing(16); text = QVBoxLayout(); text.setSpacing(3)
            if nav_key is None:
                title=QLabel(label); title.setObjectName('SettingTitle'); title.setWordWrap(True); text.addWidget(title)
            else:
                title=NavButton(('⠿  ' if nav_key!='archive' else '    ')+label,nav_key,self,settings_handle=True)
                title.setObjectName('Nav'); text.addWidget(title)
                self._nav_settings_rows[nav_key]=row
            if description:
                detail = QLabel(description); detail.setWordWrap(True); detail.setObjectName('Subtle'); text.addWidget(detail)
            line.addLayout(text, 1)
            button = ToggleButton(); button.setObjectName('Switch'); button.setCheckable(True)
            button.setAccessibleName(label); button.setMinimumWidth(126); button.setMinimumHeight(30)
            def clicked(*_):
                try: callback()
                finally: self.update_workspace_controls()
            button.clicked.connect(clicked); line.addWidget(button,0,Qt.AlignVCenter); layout.addWidget(row)
            return button
        layout=section('Collecte et automatisation')
        self._auto_button = switch('Journal automatique', 'Actif par défaut à l’ouverture ; collecte locale, même si la fenêtre est masquée. Aucun démarrage avec Windows.', self.configure_auto_journal)
        action('Journal direct','Démarrer ou arrêter le journal de cette session.',self.live_button)
        action('Collecte des activités','Suspendre ou reprendre la collecte locale.',self.collection_pause_button)
        command('Seuil d’inactivité','Définir après combien de temps sans interaction les durées cessent d’être mesurées.','Configurer…',self.edit_idle)
        layout=section('Imports et synchronisation')
        action('Imports manuels','Importer les références locales des applications autorisées.',self._settings_import_button)
        self.chrome_status.setIndent(14); layout.addWidget(self.chrome_status)
        command('Synchronisation Chrome','Choisir le profil, le mode, la précision des URL et les exclusions.','Configurer…',self.configure_chrome_sync)
        self._vlc_button = switch('Synchronisation VLC', 'Lorsque le journal est actif', self.configure_vlc_auto)
        self._vlc_status = QLabel('VLC : import manuel'); self._vlc_status.setWordWrap(True); self._vlc_status.setObjectName('Subtle'); self._vlc_status.setIndent(14); layout.addWidget(self._vlc_status)
        self._steam_button = switch('Synchronisation Steam', 'Bibliothèque locale autorisée', self.configure_steam_auto)
        self._steam_status = QLabel('Steam : import manuel'); self._steam_status.setWordWrap(True); self._steam_status.setObjectName('Subtle'); self._steam_status.setIndent(14); layout.addWidget(self._steam_status)
        layout=section('Confidentialité')
        action('Confidentialité et exclusions','Gérer les sources, les exclusions et les données enregistrées.',self._settings_privacy_button)
        layout=section('Gestion des données')
        for title,description,caption,callback in [
            ('Emplacement du stockage','Choisir où ORBIT conserve ses données locales.','Choisir…',self.choose_storage),
            ('Sauvegarde de l’historique','Créer une copie de la base de données.','Sauvegarder…',self.backup_history),
            ('Restauration de l’historique','Restaurer une sauvegarde après vérification.','Restaurer…',self.restore_history),
            ('Mode SQLite','Configurer le journal de la base de données.','Configurer…',self.edit_wal),
            ('Intégrité de la base','Vérifier la base de données.','Vérifier…',self.database_info),
            ('Archives EXPLORER','Créer une archive indépendante.','Créer…',self.explorer_archive),
            ('Effacer l’historique','Suppression définitive après confirmation.','Effacer…',self.clear_history)]:
            command(title,description,caption,callback)
        layout=section('Navigation personnalisable')
        nav_root=layout
        hint=QLabel('Réorganiser directement dans la barre latérale par glisser-déposer ou Alt+↑/↓. Fichiers, Internet, Jeux Steam et Médias VLC peuvent être masqués au premier lancement. Utilisez les interrupteurs ci-dessous ou Tout afficher pour les retrouver. Les archives restent en fin du groupe principal.'); hint.setWordWrap(True); hint.setObjectName('Subtle'); layout.addWidget(hint)
        self._visibility_buttons = {}; self._nav_settings_rows={}; self._nav_settings_layouts={}
        for group,title in (('primary','Catégories principales'),('secondary','Autres catégories')):
            label=QLabel(title); label.setObjectName('Section'); nav_root.addWidget(label)
            layout=QVBoxLayout(); layout.setSpacing(4); nav_root.addLayout(layout); self._nav_settings_layouts[group]=layout
            for key in self._nav_order:
                if nav_group(key)==group:
                    self._visibility_buttons[key] = switch(self._workspace_items[key], '', lambda k=key: self.toggle_workspace_tab(k),nav_key=key)
        layout=nav_root
        command('Visibilité des onglets','Rendre tous les onglets accessibles.','Tout afficher',lambda *_: self.change_hidden_tabs(set()))
        command('Ordre des onglets','Rétablir l’organisation initiale.','Restaurer',lambda *_: self.change_nav_order(list(self._workspace_items)))
        layout=section('Diagnostics et informations')
        action('Diagnostic local','Consulter les sources, leur état et les limites des traces.',self._settings_diagnostics)
        layout.addWidget(self.tray_hint)
        layout.addWidget(self._settings_limits)
        layout=section('Personnalisation visuelle', False)
        self._appearance=theme.Appearance()
        appearance_row=QWidget(); appearance_row.setObjectName('SettingRow'); appearance_line=QHBoxLayout(appearance_row)
        appearance_label=QLabel('Thème de l’interface (Système : lu à l’application du réglage)'); appearance_label.setWordWrap(True)
        appearance_line.addWidget(appearance_label,1)
        self._appearance_mode=QComboBox(); self._appearance_mode.addItems(list(theme.MODES))
        self._appearance_mode.setAccessibleName('Thème de l’interface'); self._appearance_mode.currentTextChanged.connect(self.choose_appearance_mode)
        appearance_line.addWidget(self._appearance_mode); layout.addWidget(appearance_row)
        accent_row=QWidget(); accent_row.setObjectName('SettingRow'); accent_line=QHBoxLayout(accent_row)
        self._accent_label=QLabel('Accent : '+theme.DEFAULT_ACCENT.upper()); accent_line.addWidget(self._accent_label,1)
        accent_button=QPushButton('Personnaliser…'); accent_button.clicked.connect(self.choose_accent); accent_line.addWidget(accent_button)
        reset_accent=QPushButton('Violet ORBIT'); reset_accent.clicked.connect(lambda *_: self.change_appearance(theme.Appearance(self._appearance.mode))); accent_line.addWidget(reset_accent)
        layout.addWidget(accent_row)
        self._windows_accent_button=switch('Couleur d’accentuation Windows','Utiliser l’accent du système à l’ouverture ou à l’application du réglage.', self.toggle_windows_accent)
        swatch_row=QWidget(); swatch_row.setObjectName('SettingRow'); swatch_line=QHBoxLayout(swatch_row)
        swatch_line.addWidget(QLabel('Couleur personnalisée'))
        swatch_line.addStretch()
        self._swatch_buttons={}
        for color in ('#6658d3','#360832','#5084cf','#318b80','#659d56','#d5a24f','#c57849','#bc5876','#999999','#50515d'):
            button=QPushButton(''); button.setFixedSize(26,26); button.setToolTip(color); button.setAccessibleName('Accent '+color)
            button.setStyleSheet('QPushButton { background:'+color+'; color:'+theme.foreground(color)+'; border:1px solid #777777; border-radius:5px; padding:0; } QPushButton:focus { border:2px solid '+theme.foreground(color)+'; }')
            self._swatch_buttons[color]=button
            button.clicked.connect(lambda checked=False,c=color: self.change_appearance(theme.Appearance(self._appearance.mode,c)))
            swatch_line.addWidget(button)
        layout.addWidget(swatch_row)
        self._glass=theme.Glass()
        self._glass_button=switch('Liquid Glass (expérimental)','Activer puis relancer ORBIT si nécessaire. Les trois modes de verre conservent le cadre arrondi. Désactivation visuelle immédiate ; cadre standard au prochain lancement.', self.toggle_glass)
        self._glass_status=QLabel(''); self._glass_status.setObjectName('Subtle'); self._glass_status.setWordWrap(True); self._glass_status.setIndent(14); layout.addWidget(self._glass_status)
        self._glass_label=QLabel('Teinte : '+self._glass.tint.upper()); self._glass_label.setObjectName('Subtle'); self._glass_label.setIndent(14); layout.addWidget(self._glass_label)
        glass_row=QWidget(); glass_row.setObjectName('LiquidGlassContainer'); glass_line=QHBoxLayout(glass_row)
        for tint in ('#8660b5','#484b50','#9b3441','#386ca3','#307d71','#4e7847'):
            button=QPushButton(''); button.setFixedSize(26,26); button.setToolTip(tint); button.setAccessibleName('Verre '+tint)
            button.setStyleSheet('background:'+tint+'; border-radius:5px;')
            button.clicked.connect(lambda checked=False,c=tint: self.change_glass(replace(self._glass,tint=c)))
            glass_line.addWidget(button)
        custom=QPushButton('Personnaliser…'); custom.clicked.connect(self.choose_glass_tint); glass_line.addWidget(custom); layout.addWidget(glass_row)
        self._glass_renderer=QPushButton('Transparent lissé'); self._glass_renderer.clicked.connect(self.toggle_glass_renderer)
        action('Mode du verre','Transparent : coins lissés ; Verre flouté : flou Windows expérimental, contour natif ; Opaque : sans transparence, coins lissés.',self._glass_renderer)
        self._glass_density=QSlider(Qt.Orientation.Horizontal); self._glass_density.setRange(0,100); self._glass_density.setTracking(False)
        self._glass_density.setAccessibleName('Densité du verre'); self._glass_density.setValue(self._glass.strength)
        self._glass_density_timer=QTimer(self); self._glass_density_timer.setSingleShot(True)
        self._glass_density_timer.timeout.connect(self.commit_glass_density)
        self._glass_density.valueChanged.connect(lambda *_: self._glass_density_timer.start(180))
        action('Densité du verre','0 % : voile minimal de contraste et de capture de la souris ; 100 % : fond opaque. Cartes et tableau ont leur propre densité. Rayon du flou système non réglable.',self._glass_density)
        command('Réinitialiser le verre','Rétablir les réglages par défaut.','Restaurer',lambda *_: self.change_glass(theme.Glass()))
        root_layout.addStretch(); page = QScrollArea(); page.setWidgetResizable(True); page.setWidget(content); page.viewport().setObjectName('LiquidSettingsViewport')
        self.update_workspace_controls(); return page

    def load_workspace(self):
        config = preferences.settings()
        try:
            self._hidden_tabs = hidden_tabs(config, self._workspace_items)
            self._nav_order = grouped_order(normalized_order(config.value(ORDER_KEY, ''), self._workspace_items))
            self._auto_journal = journal_on_open(config)
            self._vlc_auto = enabled(config, VLC_KEY)
            self._steam_path = steam_setting(config)
        except Exception:
            self._hidden_tabs = set(DEFAULT_HIDDEN) & set(self._workspace_items)
            self._nav_order = grouped_order(self._workspace_items)
            self._auto_journal = self._vlc_auto = False
            self._steam_path = None
            sources.logger.warning("Préférences espace de travail illisibles ; automatisations désactivées.")
        self.update_workspace_controls()
        self.load_appearance(config)
        try: collapsed=config.value(SIDEBAR_KEY,'expanded')=='collapsed' and config.status()==QSettings.Status.NoError
        except Exception: collapsed=False
        self.set_sidebar_mode(collapsed, animate=False)
        self.apply_nav_order()
        self._vlc_status.setText('VLC : en attente du journal' if self._vlc_auto else 'VLC : import manuel')
        self._steam_status.setText('Steam : en attente du journal' if self._steam_path else 'Steam : import manuel')
        if 'Tout' in self._hidden_tabs:
            self.set_nav('settings')

    def sync_appearance_controls(self):
        self._appearance_mode.blockSignals(True)
        try:
            label=next(label for label,mode in theme.MODES.items() if mode==self._appearance.mode)
            self._appearance_mode.setCurrentText(label)
        finally:
            self._appearance_mode.blockSignals(False)
        self._accent_label.setText('Accent : '+theme.current()['accent'].upper())
        for color,button in getattr(self,'_swatch_buttons',{}).items():
            button.setText('✓' if not self._appearance.follow_windows_accent and color==self._appearance.accent else '')
        if getattr(self,'_windows_accent_button',None) is not None:
            self._windows_accent_button.setChecked(self._appearance.follow_windows_accent)
            self._windows_accent_button.setText('Activé' if self._appearance.follow_windows_accent else 'Désactivé')

    @responsiveness.timed("thème")
    def apply_appearance(self):
        app=QApplication.instance()
        if app is not None:
            glass=getattr(self,'_glass',theme.Glass())
            self._native_glass_status=liquid_glass.apply_window_appearance(self,app,glass,prepared=getattr(self,'_liquid_prepared',False),shown=getattr(self,'_liquid_shown',False))
            theme.apply(app,self._appearance,glass,native=self._native_glass_status in ('requested','smooth','smooth_fallback'))
        palette=theme.current()
        previous=getattr(self,'_appearance_applied_palette',None)
        if getattr(self,'brand_label',None) is not None and (previous is None or (theme.luminance(previous['sidebar'])>.5)!=(theme.luminance(palette['sidebar'])>.5)):
            self.render_sidebar_mode(getattr(self,'_sidebar_collapsed',False))
        if previous is None or any(previous[k]!=palette[k] for k in ('graph','grid','bar','text','subtle','accent','panel','bg')):
            for page in getattr(self,'analytics_pages',{}).values():
                page.graph.update()
        # Density is painted by the stylesheet; rebuild rows only when their explicit ink changes.
        key=getattr(self,'_render_key',None)
        if key is not None and (previous is None or any(previous[k]!=palette[k] for k in ('bg','subtle','high','medium','low'))):
            self.render_rows(key[3],key[1])
        self._appearance_applied_palette=palette.copy()
        self.sync_appearance_controls()
        if getattr(self,'_glass_button',None) is not None: self.sync_glass_controls()

    def load_appearance(self,config):
        try:
            raw=config.value(theme.KEY,'')
            self._appearance=theme.Appearance.parse(raw) if config.status()==QSettings.Status.NoError else theme.Appearance()
        except Exception:
            self._appearance=theme.Appearance()
        try: self._glass=theme.Glass.parse(config.value(theme.GLASS_KEY,'')) if config.status()==QSettings.Status.NoError else theme.Glass()
        except Exception: self._glass=theme.Glass()
        self.apply_appearance()

    def change_appearance(self,appearance):
        if not isinstance(appearance,theme.Appearance):
            return False
        try:
            persist(preferences.settings(),theme.KEY,appearance.serialize())
        except OSError:
            self.sync_appearance_controls()
            QMessageBox.warning(self,'Apparence','Impossible d’enregistrer le réglage.')
            return False
        self._appearance=appearance
        self.apply_appearance()
        return True

    def choose_appearance_mode(self,label):
        if label in theme.MODES:
            self.change_appearance(theme.Appearance(theme.MODES[label],self._appearance.accent,self._appearance.follow_windows_accent))

    def toggle_windows_accent(self):
        self.change_appearance(theme.Appearance(self._appearance.mode,self._appearance.accent,not self._appearance.follow_windows_accent))

    def choose_accent(self,*_):
        color,accepted=QInputDialog.getText(self,'Accent personnalisé','Couleur hexadécimale (#RRGGBB) :',text=self._appearance.accent)
        if accepted:
            if not theme.valid_color(color):
                QMessageBox.warning(self,'Apparence','Utilisez une couleur #RRGGBB valide.')
                return
            self.change_appearance(theme.Appearance(self._appearance.mode,color))

    def sync_glass_controls(self):
        self._glass_button.setChecked(self._glass.enabled)
        self._glass_button.setText('Activé' if self._glass.enabled else 'Désactivé')
        self._glass_label.setText(f'Teinte : {self._glass.tint.upper()} · {self._glass.strength} %')
        status=getattr(self,'_native_glass_status','unsupported')
        self._glass_density_timer.stop()
        self._glass_density.blockSignals(True)
        try: self._glass_density.setValue(self._glass.strength)
        finally: self._glass_density.blockSignals(False)
        self._glass_renderer.setText({'acrylic':'Transparent lissé','blur':'Verre flouté','clear':'Opaque'}[self._glass.renderer])
        if status=='smooth': text='Verre transparent teinté, coins lissés de 28 px.'
        elif status=='requested': text='Flou natif demandé ; rendu et lissage du contour à confirmer sous Windows.'
        elif status=='smooth_fallback': text='Flou refusé : retour au verre transparent lissé.'
        elif status=='opaque_rounded': text='Mode opaque sans flou, coins lissés de 28 px.'
        elif status=='opaque': text='Mode opaque sans flou. Redémarrer pour retrouver le cadre standard et éviter la surface translucide.' if getattr(self,'_liquid_prepared',False) else 'Mode opaque sans flou, cadre standard.'
        elif status=='restart': text='Quitter complètement ORBIT puis relancer pour préparer la surface translucide.'
        elif status=='pending': text='Initialisation du verre à l’affichage.'
        elif self._glass.enabled: text='Effet natif indisponible : teinte opaque de secours.'
        else: text='Effet désactivé (rendu opaque). Redémarrer pour retrouver le cadre standard.' if getattr(self,'_liquid_prepared',False) else 'Effet désactivé (rendu opaque).'
        self._glass_status.setText(text)

    def change_glass(self, value):
        try: persist(preferences.settings(),theme.GLASS_KEY,value.serialize())
        except OSError:
            self.sync_glass_controls(); QMessageBox.warning(self,'Apparence','Impossible d’enregistrer le verre.'); return False
        self._glass=value; self.apply_appearance(); return True

    def toggle_glass(self):
        self.change_glass(replace(self._glass,enabled=not self._glass.enabled))

    def toggle_glass_renderer(self,*_):
        self.change_glass(replace(self._glass,renderer={'acrylic':'blur','blur':'clear','clear':'acrylic'}[self._glass.renderer]))

    def choose_glass_tint(self,*_):
        value,ok=QInputDialog.getText(self,'Teinte du verre','Couleur #RRGGBB :',text=self._glass.tint)
        if ok and theme.valid_color(value): self.change_glass(replace(self._glass,tint=value))
        elif ok: QMessageBox.warning(self,'Apparence','Couleur invalide.')

    def commit_glass_density(self):
        value=self._glass_density.value()
        if value!=self._glass.strength: self.change_glass(replace(self._glass,strength=value))

    def render_sidebar_mode(self, collapsed):
        light=theme.luminance(theme.current()['sidebar'])>.5
        for key,btn in self.nav_buttons.items():
            label='Paramètres' if key=='settings' else self._workspace_items[key]
            btn.setText('' if collapsed else ('Paramètres' if key=='settings' else sidebar_label(label,key)))
            btn.setIcon(nav_icon(key,light) if collapsed else QIcon())
            btn.setToolTip(sidebar_tooltip(label, key, collapsed))
            btn.setAccessibleName(label)
            btn.setObjectName('SidebarIcon' if collapsed else 'SidebarNav')
            btn.style().unpolish(btn); btn.style().polish(btn)
        self._secondary_button.setText('' if collapsed else 'Autres  '+('▾' if self._secondary_open else '▸'))
        self._secondary_button.setIcon(nav_icon('other',light) if collapsed else QIcon())
        self._secondary_button.setToolTip('Autres catégories')
        self._sidebar_toggle.setText('›' if collapsed else '«  Rétracter')
        self._sidebar_toggle.setToolTip('Déployer la navigation' if collapsed else 'Rétracter la navigation')
        self._sidebar_subtitle.setVisible(not collapsed); self._sidebar_section.setVisible(not collapsed)
        self._sidebar_layout.setContentsMargins(5 if collapsed else 14,12,5 if collapsed else 14,12)
        self._secondary_layout.setContentsMargins(0 if collapsed else 10,0,0,0)
        self.brand_label.setAlignment(Qt.AlignHCenter if collapsed else Qt.AlignLeft)
        if collapsed: self.brand_label.setPixmap(QPixmap(str(ASSETS/'orbit.png')).scaledToWidth(32,Qt.SmoothTransformation))
        else: set_wordmark(self.brand_label,light=light)

    def toggle_sidebar(self,*_):
        if self._sidebar_animating: return
        value=not self._sidebar_collapsed
        try: persist(preferences.settings(),SIDEBAR_KEY,'collapsed' if value else 'expanded')
        except OSError: QMessageBox.warning(self,'Navigation','Impossible d’enregistrer le réglage.'); return
        self.set_sidebar_mode(value)

    def set_sidebar_mode(self, collapsed, animate=True):
        self._sidebar_collapsed=bool(collapsed)
        target=64 if collapsed else 232
        if not animate or (getattr(self,'_liquid_prepared',False) and getattr(self,'_glass',theme.Glass()).enabled):
            self.render_sidebar_mode(collapsed); self._sidebar_scroll.setFixedWidth(target); return
        self._sidebar_animating=True; self._sidebar_toggle.setEnabled(False)
        start=self._sidebar_scroll.width()
        effect=QGraphicsOpacityEffect(self._sidebar_frame); effect.setOpacity(1.0); self._sidebar_frame.setGraphicsEffect(effect)
        switched=False
        # Animate a number, not a widget property: one writer owns both width bounds.
        anim=QVariantAnimation(self)
        self._sidebar_animation=anim; anim.setDuration(250); anim.setStartValue(start); anim.setEndValue(target)
        anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
        def progress(width):
            nonlocal switched
            self._sidebar_scroll.setFixedWidth(int(width))
            fraction=min(1.,abs(int(width)-start)/max(1,abs(target-start)))
            effect.setOpacity(1.-.85*(1.-abs(2*fraction-1)))
            if not switched and fraction>=.5:
                switched=True; self.render_sidebar_mode(collapsed)
        anim.valueChanged.connect(progress)
        def finish():
            self.render_sidebar_mode(collapsed)
            self._sidebar_frame.setGraphicsEffect(None)
            self._sidebar_scroll.setFixedWidth(target)
            self._sidebar_animating=False; self._sidebar_toggle.setEnabled(True)
            self._sidebar_animation=None; anim.deleteLater()
        anim.finished.connect(finish); anim.start()

    def toggle_secondary_navigation(self, expanded):
        self._secondary_open=bool(expanded)
        self._secondary_button.setChecked(self._secondary_open)
        self._secondary_button.setText('' if getattr(self,'_sidebar_collapsed',False) else 'Autres  '+('▾' if self._secondary_open else '▸'))
        self._secondary_panel.setVisible(self._secondary_open)

    def apply_nav_order(self):
        for key in self._nav_order:
            layout=self._secondary_layout if key in SECONDARY else self._nav_layout
            layout.removeWidget(self.nav_buttons[key])
        primary=secondary=0
        for key in self._nav_order:
            if key in SECONDARY:
                self._secondary_layout.insertWidget(secondary,self.nav_buttons[key]); secondary+=1
            else:
                self._nav_layout.insertWidget(self._nav_start+primary,self.nav_buttons[key]); primary+=1
        for group,layout in getattr(self,'_nav_settings_layouts',{}).items():
            keys=[key for key in self._nav_order if nav_group(key)==group]
            for key in keys: layout.removeWidget(self._nav_settings_rows[key])
            for i,key in enumerate(keys): layout.insertWidget(i,self._nav_settings_rows[key])

    def change_nav_order(self, order):
        if len(order) != len(self._workspace_items) or set(order) != set(self._workspace_items):
            return False
        order=grouped_order(order)
        try:
            persist(preferences.settings(), ORDER_KEY, ','.join(order))
        except OSError:
            QMessageBox.warning(self, 'Préférences', 'Impossible d’enregistrer l’ordre.'); return False
        self._nav_order = list(order); self.apply_nav_order(); return True

    def move_nav(self, source, target):
        if nav_group(source)!=nav_group(target) or 'archive' in (source,target): return False
        order = moved_order(self._nav_order, self._hidden_tabs, source, target)
        return order != self._nav_order and self.change_nav_order(order)

    def move_settings_nav(self, source, target):
        if nav_group(source)!=nav_group(target) or 'archive' in (source,target): return False
        order=moved_order(self._nav_order,set(),source,target)
        return order!=self._nav_order and self.change_nav_order(order)

    def move_settings_nav_step(self,key,delta):
        keys=[k for k in self._nav_order if nav_group(k)==nav_group(key) and k!='archive']
        if key in keys:
            i=keys.index(key)+delta
            if 0<=i<len(keys): return self.move_settings_nav(key,keys[i])
        return False

    def move_nav_step(self, key, delta):
        visible = [k for k in self._nav_order if k not in self._hidden_tabs and nav_group(k)==nav_group(key) and k!='archive']
        if key in visible:
            i = visible.index(key) + delta
            if 0 <= i < len(visible): return self.move_nav(key, visible[i])
        return False

    def update_workspace_controls(self):
        def state(button, active):
            button.setChecked(bool(active)); button.setText('Activé' if active else 'Désactivé')
        state(self._auto_button, self._auto_journal)
        state(self._vlc_button, self._vlc_auto)
        if getattr(self,'_windows_accent_button',None) is not None:
            state(self._windows_accent_button,self._appearance.follow_windows_accent)
        if getattr(self,'_steam_button',None) is not None:
            state(self._steam_button, self._steam_path)
        for key, label in self._workspace_items.items():
            visible = key not in self._hidden_tabs
            self.nav_buttons[key].setVisible(visible)
            state(self._visibility_buttons[key], visible)

    def toggle_workspace_tab(self, key):
        self.change_hidden_tabs(self._hidden_tabs ^ {key})

    def change_hidden_tabs(self, hidden):
        hidden = set(hidden) & set(self._workspace_items)
        try:
            persist(preferences.settings(), HIDDEN_KEY, ','.join(sorted(hidden)))
        except OSError:
            QMessageBox.warning(self, 'Préférences', 'Impossible d’enregistrer le réglage.'); return
        newly_visible=self._hidden_tabs-hidden if hasattr(self,'_hidden_tabs') else set()
        self._hidden_tabs = hidden; self.update_workspace_controls()
        if newly_visible & SECONDARY and getattr(self,'_secondary_button',None) is not None:
            self.toggle_secondary_navigation(True)
        if self._workspace_active in hidden:
            self.set_nav('settings')

    def configure_auto_journal(self, *_):
        value = not self._auto_journal
        if value and QMessageBox.question(self, 'Journal automatique',
                'Autoriser O.R.B.I.T. à démarrer le journal local à chaque ouverture de l’application ? Logiciels au premier plan, dossiers Explorer et durées indicatives. Pas de frappe, clic ni titre de fenêtre. La collecte continue si la fenêtre est masquée. Aucun démarrage avec Windows. Tu peux arrêter le journal ou retirer cette autorisation ici.',
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        try:
            persist(preferences.settings(), AUTO_KEY, 'accepted-v1' if value else '')
        except OSError:
            QMessageBox.warning(self, 'Préférences', 'Impossible d’enregistrer le réglage.'); return
        self._auto_journal = value; self.update_workspace_controls()
        self.status.setText('Préférence enregistrée pour la prochaine ouverture. Le journal actuel reste inchangé.')

    def configure_vlc_auto(self, *_):
        if not self.worker_idle(): return
        value = not self._vlc_auto
        if value and QMessageBox.question(self, 'Synchronisation VLC',
                'Autoriser la lecture périodique du fichier de médias récents de ton profil VLC local lorsque le journal est actif ? Les noms et chemins sont conservés en clair, sans date de lecture certaine. Les exclusions s’appliquent. Aucun média n’est ouvert ; VLC peut n’actualiser sa liste qu’à sa fermeture. Effacer une référence dans VLC ne l’efface pas d’O.R.B.I.T.',
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        def save():
            persist(preferences.settings(), VLC_KEY, 'accepted-v1' if value else '')
        self.submit_maintenance('Réglages VLC',save,lambda _:self.apply_vlc_auto(value),
            lambda _:QMessageBox.warning(self,'Préférences','Impossible d’enregistrer le réglage.'))

    def set_vlc_auto(self, value):
        # Synchronous path reserved for explicit clear-history consent revocation.
        persist(preferences.settings(), VLC_KEY, 'accepted-v1' if value else '')
        WorkspaceMixin.apply_vlc_auto(self,value)

    def apply_vlc_auto(self,value):
        self._vlc_auto = value; self._vlc_next = 0.0
        if getattr(self,"_reference_reader",None) is not None: WorkspaceMixin.invalidate_reference_reads(self)
        self.update_workspace_controls()
        self._vlc_status.setText('VLC : en attente du journal' if value else 'VLC : import manuel')

    def configure_steam_auto(self, *_):
        if not self.worker_idle(): return
        path=None
        if not self._steam_path:
            if QMessageBox.question(self, 'Synchronisation Steam',
                    'Autoriser la lecture des manifestes d’une bibliothèque Steam locale que tu contrôles, toutes les 60 secondes lorsque le journal est actif ? Dernière activité déclarée, sans preuve de lancement ni attribution à un compte. Les manifestes peuvent refléter plusieurs comptes ayant utilisé cette bibliothèque. Aucun accès aux comptes ni aux jeux eux-mêmes. Les exclusions s’appliquent. Effacer une référence dans Steam ne l’efface pas d’O.R.B.I.T.',
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
            start = str(Path(os.environ.get('ProgramFiles(x86)',r'C:\Program Files (x86)'))/'Steam'/'steamapps')
            path = QFileDialog.getExistingDirectory(self,'Bibliothèque Steam locale (steamapps)',start)
            if not path: return
        def save():
            checked=details.checked_local(path,directory=True) if path else None
            if checked is not None and checked.name.casefold()!='steamapps':
                raise ValueError('Choisissez steamapps.')
            persist(preferences.settings(),STEAM_KEY,'accepted-v1:'+str(checked) if checked else '')
            return checked
        self.submit_maintenance('Réglages Steam',save,self.apply_steam_auto,
            lambda _:QMessageBox.warning(self,'Steam','Bibliothèque locale indisponible ou préférence non enregistrée.'))

    def set_steam_auto(self,path):
        # Synchronous path reserved for explicit clear-history consent revocation.
        persist(preferences.settings(),STEAM_KEY,'accepted-v1:'+str(path) if path else '')
        WorkspaceMixin.apply_steam_auto(self,path)

    def apply_steam_auto(self,path):
        self._steam_path=path; self._steam_next=0.0
        if getattr(self,'_reference_reader',None) is not None: self._reference_reader.invalidate()
        self.update_workspace_controls()
        self._steam_status.setText('Steam : en attente du journal' if path else 'Steam : import manuel')

    def invalidate_reference_reads(self):
        reader=getattr(self,'_reference_reader',None)
        if reader is not None:
            reader.invalidate()
            for source, active in (('VLC',getattr(self,'_vlc_auto',False)),('Steam',getattr(self,'_steam_path',None))):
                label=getattr(self,'_'+source.lower()+'_status',None)
                if label is not None:
                    label.setText(source+(' : en attente du journal' if active else ' : import manuel'))

    def reference_allowed(self):
        return not (self._temporary_storage or not self.collector.enabled or self._collection_paused or self._quitting or self._session_ending or self._pending_stop or self._pending_scan is not None or self._worker is None or getattr(self,'_modal_barrier',False) or getattr(self,'_maintenance_active',False))

    def reference_path(self,source):
        return (vlc_path() if self._vlc_auto else None) if source=='VLC' else self._steam_path

    def maybe_sync_vlc(self):
        # One bounded read-only lane per source; one serialized writer.
        import time
        reader=self._reference_reader
        if reader is None: return
        lanes=getattr(reader,'lanes',None)
        readers=tuple(lanes.values()) if lanes is not None else (reader,)
        for lane in readers:
            if lane.request is not None:
                lane.poll()
                if lane.slow_notice():
                    source=lane.request.source
                    getattr(self,'_'+source.lower()+'_status').setText(source+' : lecture lente ou bloquée ; reprise limitée à un lecteur de secours.')
        if not any(lane.ready is not None for lane in readers) and (not self.reference_allowed()
                or (not self._vlc_auto and self._steam_path is None)):
            return
        def valid(req):
            return (self.reference_allowed() and req.db==storage.DB_PATH and req.rules==sources.EXCLUSIONS
                    and req.path==self.reference_path(req.source))
        def status(source):
            return self._vlc_status if source=='VLC' else self._steam_status
        def defer(req,lane):
            if req.revision==lane.revision:
                setattr(self,'_'+req.source.lower()+'_next',time.monotonic()+60)
        def failed(req,lane):
            defer(req,lane)
            status(req.source).setText(req.source+' : indisponible, nouvel essai différé')
        def admit(req,batch,lane):
            if self._worker.busy: return False
            if lane.already_committed(req,batch):
                defer(req,lane)
                status(req.source).setText(req.source+' : à jour' + (' ; résultat partiel' if batch.limited else ''))
                return True
            def done(result):
                lane.mark_committed(req,batch)
                defer(req,lane)
                msg=f'{req.source} : {result.inserted} nouvelles références'
                if req.source=='VLC': msg+=' (date inconnue)'
                if result.ignored: msg+=f' ; {result.ignored} ignorées'
                if result.limited: msg+=' ; limite atteinte, résultat partiel'
                status(req.source).setText(msg)
                if result.inserted and not self.view_paused and self.current_view=='history': self.refresh_table(keep=True)
            def write():
                try: return details.commit_references(req.db,batch)
                except Exception: raise RuntimeError('Écriture des références impossible.') from None
            return self.submit_job('synchronisation '+req.source,write,done,lambda _exc:failed(req,lane))
        for lane in readers:
            lane.take(valid,lambda req,batch,lane=lane:admit(req,batch,lane),lambda req,lane=lane:failed(req,lane))
        if not self.reference_allowed() or self._worker.busy: return
        now=time.monotonic()
        # Oldest deadline wins. A slow VLC read cannot repeatedly win over
        # an already-due Steam read; wait a minute after completion as well.
        candidates=[('VLC','_vlc_next',details.prepare_vlc),('Steam','_steam_next',details.prepare_steam)]
        for source,next_attr,prepare in sorted(candidates,key=lambda item:getattr(self,item[1])):
            if now<getattr(self,next_attr): continue
            path=self.reference_path(source)
            if path is None: continue
            lane=lanes[source] if lanes is not None else reader
            try:
                accepted=lane.submit(source,path,storage.DB_PATH,sources.EXCLUSIONS,prepare)
            except Exception:
                setattr(self,next_attr,now+60)
                status(source).setText(source+' : lecteur indisponible, nouvel essai différé')
                continue
            if accepted:
                setattr(self,next_attr,now+60)
                status(source).setText(source+' : lecture en cours…')
                break
