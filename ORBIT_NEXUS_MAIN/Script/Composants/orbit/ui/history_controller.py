"""History responsibilities extracted from MainWindow; owner-thread contract unchanged."""
import ntpath
from orbit.core import history
from orbit.core import storage
from orbit.core import trace_paths
from orbit.core.history_reader import Request
from orbit.ui import polling
from orbit.ui import responsiveness
from orbit.ui.navigation import SECONDARY
import time
from pathlib import Path
from datetime import datetime
from datetime import timedelta
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication
from PySide6.QtWidgets import QTreeWidgetItem
from orbit.collectors import sources
from orbit.collectors import details
from orbit.ui import theme
from orbit.ui import annex
from orbit.ui.annex_view import AnnexMixin
from orbit.ui.window_common import NAV_CATEGORIES, RELIABILITY_COLORS, SCOPE_LABELS, day_label

class HistoryMixin:
    def request_analysis(self,req):
        reader=getattr(self,'_analytics_reader',None)
        if reader is None or self._quitting or getattr(self,'_modal_barrier',False) or self.current_view!=req.mode:
            return False
        accepted=reader.request(req)
        if accepted: polling.set_active(self,True)
        return accepted

    def process_analytics_reader(self):
        if self._quitting or getattr(self,'_modal_barrier',False) or QApplication.activeModalWidget() is not None or QApplication.activePopupWidget() is not None:
            return
        outcome=self._analytics_reader.poll()
        if outcome is None:
            return
        req=outcome.request
        page=self.analytics_pages.get(req.mode)
        if page is None or self.current_view!=req.mode or req.db!=Path(storage.DB_PATH) or page.current_request()!=req:
            return
        if outcome.error is not None:
            page.analysis_failed(outcome.error)
        else:
            page.present_analysis(outcome.value)

    @responsiveness.timed("navigation")
    def set_nav(self, category):
        if isinstance(self,AnnexMixin): self._timed_range=None
        reader=getattr(self,"_analytics_reader",None)
        if reader is not None:
            reader.invalidate()
        if category in getattr(self,"_hidden_tabs",set()):
            category = "settings"
        if category in SECONDARY and hasattr(self, '_secondary_open'):
            self.toggle_secondary_navigation(True)
        self._workspace_active = category
        if isinstance(self,AnnexMixin): self._annex_summary.hide()
        if isinstance(self,AnnexMixin) and category in ("settings","processes","stats","timeline","calendar"): self.close_inspector()
        for btn in self.nav_buttons.values():
            btn.setChecked(False)
        self.nav_buttons[category].setChecked(True)
        if category == "settings":
            self.current_view = category
            self.pages.setCurrentWidget(self.workspace_page)
            return
        if category == "processes":
            self.current_view = category
            self.pages.setCurrentWidget(self.process_page)
            self.refresh_processes()
            return
        if category in self.analytics_pages:
            self.current_view = category
            page = self.analytics_pages[category]
            self.pages.setCurrentWidget(page)
            page.refresh()
            return
        self.current_view = "history"
        self.pages.setCurrentWidget(self.history_page)
        self.filter_category = category
        for widget in (getattr(self,"application_filter",None),getattr(self,"event_filter",None)):
            if widget is not None:
                widget.blockSignals(True); widget.setCurrentIndex(0); widget.blockSignals(False)
        if self.source_filter.currentText() != "Tout":
            self.source_filter.blockSignals(True)
            self.source_filter.setCurrentIndex(0)
            self.source_filter.blockSignals(False)
        if category in ("archive", "Tout", "web", "games", "media"):
            self.scope_filter.blockSignals(True)
            self.scope_filter.setCurrentIndex(1 if category == "archive" else 2 if category in ("web", "games", "media") else 0)
            self.scope_filter.blockSignals(False)
        self.filters_changed()

    def open_day_history(self, day):
        self.set_nav("Tout")
        if "Tout" in getattr(self,"_hidden_tabs",set()):
            return
        self.reset_filters()
        for widget in (self.scope_filter,self.period,self.start_date,self.end_date):
            widget.blockSignals(True)
        self.scope_filter.setCurrentIndex(2)
        self.start_date.setDate(day)
        self.end_date.setDate(day)
        self.period.setCurrentText("Personnalisée")
        for widget in (self.scope_filter,self.period,self.start_date,self.end_date):
            widget.blockSignals(False)
        self.filters_changed()

    def show_scope_menu(self):
        from PySide6.QtWidgets import QMenu
        menu = QMenu(self)
        labels = {f"{h} dernières heures": f"{h}H" for h in (2,4,6,12,24)}
        for label in sorted(SCOPE_LABELS, key=lambda x: (x not in labels, int(labels[x][:-1]) if x in labels else 0)):
            action = menu.addAction(labels.get(label, label))
            action.setCheckable(True)
            action.setChecked(self.scope_filter.currentText() == label)
            action.triggered.connect(lambda checked=False, value=label: self.scope_filter.setCurrentText(value))
        chip = self._filter_chips["scope"]
        menu.exec(chip.mapToGlobal(chip.rect().bottomLeft()))

    def scope_changed(self, *_):
        if self.filter_category == "archive" and self.scope_filter.currentText() != "Archives (auto. et manuelles)":
            self.nav_buttons["archive"].setChecked(False)
            self.filter_category = "Tout"
            if "Tout" in getattr(self,"_hidden_tabs",set()):
                self.set_nav("settings")
                return
            self.nav_buttons["Tout"].setChecked(True)
            self._workspace_active = "Tout"
        self.filters_changed()

    def on_search(self, text):
        self.search_text = text
        reader=getattr(self, "_history_reader", None)
        if reader is not None:
            reader.invalidate()
            self._history_pending_auto=False
            self.history_loading(clear=True)
        self.search_timer.start(responsiveness.SEARCH_DEBOUNCE_MS)

    def filters_changed(self, *_):
        self.search_timer.stop()
        self.current_page = 0
        self.date_panel.setVisible(self.period.currentText() == "Personnalisée")
        if isinstance(self,AnnexMixin): self.update_filter_chips()
        self.refresh_table()

    def reset_filters(self):
        if isinstance(self,AnnexMixin): self._timed_range=None
        extra_widgets=tuple(w for w in (getattr(self,"application_filter",None),getattr(self,"event_filter",None)) if w is not None)
        widgets=(self.search,self.period,self.source_filter,self.reliability_filter,*extra_widgets)
        for widget in widgets:
            widget.blockSignals(True)
        self.search.clear()
        self.search_text = ""
        for widget in widgets[1:]:
            widget.setCurrentIndex(0)
        for widget in widgets:
            widget.blockSignals(False)
        # Réinitialiser la famille sans quitter le périmètre d’archives choisi.
        if self.filter_category not in ('web','games','media'):
            self.filter_category = "archive" if self.scope_filter.currentText() == "Archives (auto. et manuelles)" else "Tout"
        if self.filter_category in getattr(self,"_hidden_tabs",set()):
            self.set_nav("settings")
            return
        self._workspace_active = self.filter_category
        for category, button in self.nav_buttons.items():
            button.setChecked(category == self.filter_category)
        self.filters_changed()

    def active_filters(self):
        period = self.period.currentText()
        cls=annex.TimedFilters if getattr(self,"_timed_range",None) is not None else history.Filters
        extra=dict(zip(("start_time","end_time"),self._timed_range)) if cls is annex.TimedFilters else {}
        event=getattr(self,'event_filter',None)
        application=getattr(self,'application_filter',None)
        event_value=event.currentText() if event is not None else ''
        app_value=application.currentText() if application is not None else ''
        return cls(term=self.search_text, categories=NAV_CATEGORIES.get(self.filter_category, ()),
            category=event_value if isinstance(event_value,str) and event_value!='Tout' else '',
            application=app_value if isinstance(app_value,str) and app_value!='Tout' else '', 
            scope=SCOPE_LABELS.get(self.scope_filter.currentText(), history.SCOPE_RECENT),
            source=self.source_filter.currentText(),
            reliability=self.reliability_filter.currentText(),
            period=period,
            start=self.start_date.date().toPython() if period == "Personnalisée" else None,
            end=self.end_date.date().toPython() if period == "Personnalisée" else None, **extra)

    def change_page(self, delta):
        self.current_page += delta
        self.refresh_table()

    # ------------------------------------------------------------------
    # Affichage (regroupement par jour dans l'arbre)
    # ------------------------------------------------------------------

    def history_loading(self, *, clear):
        self._displayed_filters = None
        if clear:
            if isinstance(self,AnnexMixin): self.close_inspector()
            self.tree.clear()
            self._render_key = None
        self.tree.setEnabled(False)
        self.prev_page.setEnabled(False)
        self.next_page.setEnabled(False)
        self.page_label.setText("…")
        self.count_label.setText("Recherche…")
        self.status.setText("Lecture de l’historique en arrière-plan…")

    def refresh_table(self, *, keep=False):
        if not hasattr(self, "tree"):
            return
        try:
            as_of = time.time()
            filters = self.active_filters()
            today = datetime.fromtimestamp(as_of).date()
            reader = getattr(self, "_history_reader", None)
            if reader is not None:
                req = Request(Path(storage.DB_PATH), filters, self.current_page, as_of, today)
                # Auto-refresh of the same view keeps the already valid snapshot
                # usable. Explicit refreshes remove stale rows immediately.
                key=self._render_key
                self._history_pending_auto=bool(keep and key and key[0]==str(req.db)
                    and key[2]==req.page and self._displayed_filters==filters)
                if not self._history_pending_auto:
                    self.history_loading(clear=True)
                if not reader.request(req):
                    raise RuntimeError('Lecteur d’historique fermé.')
                polling.set_active(self,True)
                return
            result = annex.query_page(storage.DB_PATH, filters, self.current_page, today=today, now=as_of, include_ids=True)
        except Exception as exc:
            self.history_read_failed(exc)
            return
        self.present_history(result, filters, as_of, today)

    def process_history_reader(self):
        # Do not replace items while a nested modal or context menu uses them.
        if self._quitting or getattr(self,"_modal_barrier",False) or QApplication.activeModalWidget() is not None or QApplication.activePopupWidget() is not None:
            return
        outcome = self._history_reader.poll()
        if outcome is None:
            return
        auto=getattr(self,'_history_pending_auto',False)
        self._history_pending_auto=False
        req = outcome.request
        if getattr(self,'current_view','history')!='history':
            return  # Do not rebuild a hidden table; navigation submits a fresh query.
        # Only the latest request for the current database/filter can be shown.
        if req.db != Path(storage.DB_PATH) or req.filters != self.active_filters() or req.page != self.current_page:
            return
        if auto and (self.view_paused or responsiveness.history_interacting(self)):
            return
        if outcome.error is not None:
            if auto:
                self.status.setText('Actualisation différée ; affichage précédent conservé.')
                sources.logger.warning('Actualisation de l’historique différée (%s).',type(outcome.error).__name__)
            else:
                self.history_read_failed(outcome.error)
        else:
            try:
                self.present_history(outcome.value, req.filters, req.now, req.today)
            except Exception as exc:
                self.history_read_failed(exc)

    def history_read_failed(self, exc):
        self._history_pending_auto=False
        self._render_key = None
        self._displayed_filters = None
        if isinstance(self,AnnexMixin): self.close_inspector()
        self.tree.clear()
        self.tree.setEnabled(True)
        self.prev_page.setEnabled(False)
        self.next_page.setEnabled(False)
        self.page_label.setText("—")
        self.count_label.setText("—")
        self.status.setText(str(exc))
        if not isinstance(exc, ValueError):
            sources.logger.error("Lecture de l’historique impossible", exc_info=(type(exc), exc, exc.__traceback__))

    def update_history_facets(self, facets):
        for combo,values in zip((self.source_filter,self.event_filter,self.application_filter),facets):
            current=combo.currentText()
            options=['Tout',*values]
            if current and current not in options: options.append(current)
            if [combo.itemText(i) for i in range(combo.count())]==options: continue
            combo.blockSignals(True)
            try:
                combo.clear(); combo.addItems(options); combo.setCurrentText(current or 'Tout')
            finally: combo.blockSignals(False)

    def present_history(self, result, filters, as_of, today):
        rows, count, page, total, today_count = result[:5]
        if len(result)>5:
            self.update_history_facets(result[5])
        self._view_as_of = as_of
        self._displayed_filters = filters
        self.tree.setEnabled(True)
        self.current_page = page
        render_key = (str(storage.DB_PATH), today, page, tuple(rows))
        if render_key != self._render_key:
            self.render_rows(rows, today)
            self._render_key = render_key

        self.stat_total[1].setText(str(count))
        self.stat_today[1].setText(str(today_count))
        self.sync_live_status()
        pages = max(1, (count + history.PAGE_SIZE - 1) // history.PAGE_SIZE)
        self.page_label.setText(f"Page {page+1} / {pages}")
        self.prev_page.setEnabled(page > 0)
        self.next_page.setEnabled(page+1 < pages)
        self.count_label.setText(f"{page*history.PAGE_SIZE+1 if rows else 0}–{page*history.PAGE_SIZE+len(rows)} / {count} traces")
        if self.view_paused:
            self.status.setText("Affichage figé : le journal continue si activé.")
        elif not rows:
            self.status.setText("Aucune trace avec ces filtres. Voir Archives, Tout l’historique ou Diagnostics.")
        else:
            self.status.setText("Filtres appliqués · dates indicatives, pas preuves d’ouverture.")

    def mark_history_interaction(self,*_):
        self._history_interaction_at=time.monotonic()

    @responsiveness.timed("historique")
    def render_rows(self, rows, today):
        # Freeze visual updates, not data collection. Selection changes are
        # published once after the complete replacement, including on failure.
        try:
            with responsiveness.batch_tree(self.tree):
                self._populate_history_rows(rows,today)
        finally:
            if isinstance(self,AnnexMixin): self.update_selection_actions()

    def _populate_history_rows(self, rows, today):
        selected_ids = set(self.selected_event_ids())
        current = self.tree.currentItem()
        selected_id = current.data(2, Qt.UserRole) if current is not None else None
        if not isinstance(selected_id, int) or selected_id not in selected_ids:
            selected_id = None
        scroll = self.tree.verticalScrollBar()
        old_scroll = scroll.value()
        selected_item = None
        selected_items = []
        self.tree.clear()
        yesterday = today - timedelta(days=1)

        groups = {}
        order = []
        for target, event_time, source, display_name, category, reliability, note, event_id in rows:
            dt = history.event_datetime(event_time)
            label = day_label(dt.date(), today, yesterday) if dt else "Date inconnue / non fiable"
            if label not in groups:
                groups[label] = []
                order.append(label)
            groups[label].append((dt, target, source, display_name, category, reliability, note, event_id, event_time))

        top_items=[]
        for label in order:
            items = groups[label]
            day_item = QTreeWidgetItem([f"{label}  ·  {len(items)} élément(s) sur cette page", "", "", "", "", ""])
            day_item.setFlags(Qt.ItemIsEnabled)
            f = day_item.font(0)
            f.setBold(True)
            day_item.setFont(0, f)
            day_item.setForeground(0, QColor(theme.current()["subtle"]))
            top_items.append(day_item)
            children=[]
            for dt, target, source, display_name, category, reliability, note, event_id, event_time in items:
                folder = trace_paths.display_target(target)
                name = display_name or (ntpath.basename(target.rstrip("\\/")) or target if target else "?")
                values=[
                    dt.strftime("%H:%M:%S") if dt else "—", name, folder,
                    category or "", source or "", ("● " + reliability) if reliability in RELIABILITY_COLORS else (reliability or ""),
                ]
                child=QTreeWidgetItem(values)
                child.setData(0, Qt.UserRole, target)
                child.setData(2, Qt.UserRole, event_id)
                child.setData(3, Qt.UserRole, event_time if dt else None)
                child.setData(1, Qt.UserRole, [dt.isoformat(sep=" ", timespec="seconds") if dt else history.UNKNOWN_DATE, name, target or "", category or "", source or "", ("● " + reliability) if reliability in RELIABILITY_COLORS else (reliability or ""), note or ""])
                if isinstance(self,AnnexMixin): child.setIcon(1,self.generic_trace_icon(category))
                color = RELIABILITY_COLORS.get(reliability)
                if color:
                    child.setForeground(5, QColor(theme.current()[color]))
                for col,value in enumerate(values):
                    child.setToolTip(col, "\n".join(v for v in (value, target or "", note or "") if v))
                children.append(child)
                if selected_id == event_id:
                    selected_item = child
                if event_id in selected_ids:
                    selected_items.append(child)
            day_item.addChildren(children)
        self.tree.addTopLevelItems(top_items)
        for day_item in top_items:
            day_item.setFirstColumnSpanned(True)
            day_item.setExpanded(True)

        if selected_item is not None:
            self.tree.setCurrentItem(selected_item)
        for item in selected_items:
            item.setSelected(True)
        scroll.setValue(old_scroll)
        if isinstance(self,AnnexMixin):
            if self._inspected is not None and not any(row[-1]==self._inspected[1] for row in rows): self.close_inspector()

    def set_view_paused(self, enabled):
        self.view_paused = bool(enabled)
        self.pause_view.setText("Reprendre l’affichage" if enabled else "Figer l’affichage")
        if not enabled:
            self.refresh_table()
        else:
            reader=getattr(self,'_history_reader',None)
            if reader is not None and getattr(self,'_history_pending_auto',False):
                reader.invalidate()
                self._history_pending_auto=False
            self.status.setText("Affichage figé : le journal continue si activé. Actualiser ou changer les filtres pour une nouvelle vue.")

    def refresh_automatic(self):
        reader=getattr(self,"_history_reader",None)
        if reader is not None and reader.busy:
            return
        if getattr(self, "_worker", None) is not None and self._worker.busy:
            return
        # Pas de reconstruction pendant la lecture d’une page ancienne, un menu ou un dialogue.
        if (self.view_paused or self.current_page > 0 or not self.isVisible()
                or self.isMinimized() or QApplication.activeModalWidget() is not None
                or QApplication.activePopupWidget() is not None):
            return
        if responsiveness.history_interacting(self):
            return
        if time.monotonic() - self._last_auto_refresh < 3:
            return
        self._last_auto_refresh = time.monotonic()
        if getattr(self,"current_view","history") == "history":
            self.refresh_table(keep=True) if reader is not None else self.refresh_table()

    def show_usage(self):
        self.set_nav("stats")
