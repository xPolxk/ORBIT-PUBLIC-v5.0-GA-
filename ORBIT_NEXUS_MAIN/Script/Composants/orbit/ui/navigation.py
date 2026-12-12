"""Reorder navigation by stable keys; hidden items retain their slots."""
from PySide6.QtCore import Qt, QMimeData
from PySide6.QtGui import QDrag, QIcon
from orbit.ui.branding import ASSETS
from PySide6.QtWidgets import QApplication, QPushButton
from orbit.ui import theme

def nav_icon(key,light=False):
    return QIcon(str(ASSETS/'navigation'/((key if key in NAV_ICON_KEYS else 'other')+('_light' if light else '_dark')+'.png')))

NAV_ICON_KEYS = frozenset({'Tout','files','folders','apps','web','games','media','processes','references','archive','stats','timeline','calendar','settings','other'})

MIME = 'application/x-orbit-tab'

from orbit.ui.navigation_model import (ORDER_KEY, SECONDARY, DEFAULT_HIDDEN,
    nav_group, grouped_order, normalized_order, moved_order, sidebar_label)


class NavButton(QPushButton):
    def __init__(self, label, key, owner, settings_handle=False):
        super().__init__(label)
        self.key = key; self.owner = owner; self._press = None; self._dragged = False
        self.settings_handle = settings_handle
        self.setAcceptDrops(True)
        self.setToolTip('Archives : dernier onglet du groupe principal.' if key == 'archive' else 'Maintenir et glisser pour déplacer ; Alt+↑/↓ au clavier.')

    def mousePressEvent(self, event):
        self._dragged = False
        self._press = event.position().toPoint() if event.button() == Qt.MouseButton.LeftButton else None
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        self._press = None
        if self._dragged:
            self._dragged = False; self.setDown(False); event.accept(); return
        super().mouseReleaseEvent(event)

    def mouseMoveEvent(self, event):
        if self.key != 'archive' and self._press is not None and event.buttons() & Qt.MouseButton.LeftButton:
            if (event.position().toPoint() - self._press).manhattanLength() >= QApplication.startDragDistance():
                self._press = None; self._dragged = True; self.setDown(False)
                drag = QDrag(self); mime = QMimeData(); mime.setData(MIME, b'1'); drag.setMimeData(mime)
                drag.exec(Qt.DropAction.MoveAction)
                event.accept(); return
        super().mouseMoveEvent(event)

    def accepts(self, event):
        source = event.source()
        return (isinstance(source, NavButton) and source.owner is self.owner and source is not self
                and source.settings_handle == self.settings_handle
                and nav_group(source.key)==nav_group(self.key) and 'archive' not in (source.key,self.key)
                and event.mimeData().hasFormat(MIME))

    def dragEnterEvent(self, event):
        if self.accepts(event):
            self.setStyleSheet('QPushButton { border: 2px solid '+theme.current()['focus']+'; }')
            event.acceptProposedAction()
        else: event.ignore()

    def dragMoveEvent(self, event):
        if self.accepts(event): event.acceptProposedAction()
        else: event.ignore()

    def dragLeaveEvent(self, event):
        self.setStyleSheet(''); event.accept()

    def dropEvent(self, event):
        self.setStyleSheet('')
        move=self.owner.move_settings_nav if self.settings_handle else self.owner.move_nav
        if self.accepts(event) and move(event.source().key, self.key):
            event.acceptProposedAction()
        else: event.ignore()

    def keyPressEvent(self, event):
        if event.modifiers() == Qt.KeyboardModifier.AltModifier and event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            move=self.owner.move_settings_nav_step if self.settings_handle else self.owner.move_nav_step
            move(self.key, -1 if event.key() == Qt.Key.Key_Up else 1)
            event.accept(); return
        super().keyPressEvent(event)
