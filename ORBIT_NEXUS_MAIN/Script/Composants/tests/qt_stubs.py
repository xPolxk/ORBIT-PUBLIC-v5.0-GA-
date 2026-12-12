"""Stub minimal de PySide6, réservé aux tests.

Objectif unique : permettre d'importer `app.py` et d'exercer sa logique pure
(base de données, migration) sur une machine sans PySide6 installé — Linux
compris — sans dépendre d'un véritable environnement graphique Qt.

Ce module ne doit JAMAIS être importé par l'application elle-même : il ne
fournit aucune fonctionnalité d'interface réelle, seulement des classes
muettes suffisantes pour que les instructions de niveau module de `app.py`
(définition de styles, de la classe MainWindow, etc.) s'exécutent sans
erreur à l'import. Les tests de fumée instancient aussi `MainWindow` avec ces classes muettes ; ils ne vérifient pas le rendu réel.

Usage, en tête d'un fichier de test :

    from tests import qt_stubs  # avant le module Qt
    from orbit.ui import main
"""

import sys
import types
from enum import Enum


class _DummyMeta(type):
    """Permet aux accès d'attribut sur la CLASSE elle-même (ex: constantes
    d'énumération Qt comme `Qt.UserRole` ou `QHeaderView.ResizeToContents`,
    jamais instanciées) de retomber sur une DummyClass eux aussi."""

    def __getattr__(cls, name):
        return DummyClass()


class DummyClass(metaclass=_DummyMeta):
    def __init__(self, *args, **kwargs):
        pass

    def __getattr__(self, name):
        return DummyClass()

    def __call__(self, *args, **kwargs):
        return DummyClass()


class SettingsMeta(_DummyMeta):
    def __getattr__(cls, name):
        if name in ('NoError', 'IniFormat'):
            raise AttributeError(name)
        return super().__getattr__(name)


class SettingsStub(DummyClass, metaclass=SettingsMeta):
    # Qt 6 scoped enums are not attributes of a QSettings instance.
    class Status(Enum):
        NoError = 0
        AccessError = 1
        FormatError = 2

    class Format(Enum):
        IniFormat = 1

    def __getattr__(self, name):
        if name in ('NoError', 'IniFormat'):
            raise AttributeError(name)
        return super().__getattr__(name)

    def status(self):
        return self.Status.NoError


class ComboBoxStub(DummyClass):
    def __init__(self, *args, **kwargs):
        self.items = []
        self.index = -1

    def addItems(self, items):
        self.items.extend(items)
        if self.index == -1 and self.items:
            self.index = 0

    def clear(self):
        self.items=[]; self.index=-1

    def count(self):
        return len(self.items)

    def itemText(self,index):
        return self.items[index]

    def currentText(self):
        return self.items[self.index] if 0 <= self.index < len(self.items) else ''

    def setCurrentIndex(self, index):
        self.index = index if 0 <= index < len(self.items) else -1

    def setCurrentText(self, text):
        if text in self.items:
            self.index = self.items.index(text)


class ScrollBarStub(DummyClass):
    def __init__(self):
        self.position = 0

    def value(self):
        return self.position

    def setValue(self, value):
        self.position = value


class TreeWidgetStub(DummyClass):
    def __init__(self, *args, **kwargs):
        self.scroll = ScrollBarStub()

    def selectedItems(self):
        return []

    def currentItem(self):
        return None

    def verticalScrollBar(self):
        return self.scroll


def _make_module(name, **attrs):
    mod = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(mod, key, value)
    sys.modules[name] = mod
    return mod


_make_module("PySide6")
_make_module(
    "PySide6.QtCore",
    Qt=DummyClass, QMimeData=DummyClass, QTimer=DummyClass, QFileSystemWatcher=DummyClass,
    QDate=DummyClass, QSettings=SettingsStub, QLockFile=DummyClass, QPropertyAnimation=DummyClass, QVariantAnimation=DummyClass, QEasingCurve=DummyClass, QRectF=DummyClass,
)
_make_module(
    "PySide6.QtGui",
    QShortcut=DummyClass, QKeySequence=DummyClass, QDrag=DummyClass, QFont=DummyClass, QColor=DummyClass, QIcon=DummyClass, QPixmap=DummyClass, QPainter=DummyClass, QPen=DummyClass,
    QRadialGradient=DummyClass, QGuiApplication=DummyClass, QTextCharFormat=DummyClass,
)
_make_module(
    "PySide6.QtWidgets",
    QDialog=DummyClass, QSplitter=DummyClass, QApplication=DummyClass, QMainWindow=DummyClass, QWidget=DummyClass,
    QVBoxLayout=DummyClass, QHBoxLayout=DummyClass, QLabel=DummyClass,
    QLineEdit=DummyClass, QPushButton=DummyClass, QTreeWidget=TreeWidgetStub,
    QTreeWidgetItem=DummyClass, QHeaderView=DummyClass, QFrame=DummyClass,
    QMessageBox=DummyClass, QInputDialog=DummyClass, QFileDialog=DummyClass, QComboBox=ComboBoxStub,
    QMenu=DummyClass, QAbstractItemView=DummyClass, QProgressBar=DummyClass,
    QDateEdit=DummyClass, QSlider=DummyClass, QGraphicsOpacityEffect=DummyClass, QSystemTrayIcon=DummyClass, QCalendarWidget=DummyClass, QStackedWidget=DummyClass, QScrollArea=DummyClass,
)
