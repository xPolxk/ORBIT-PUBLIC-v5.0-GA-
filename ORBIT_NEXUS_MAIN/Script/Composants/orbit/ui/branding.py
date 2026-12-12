"""Identité ORBIT, ressources embarquées et variantes lisibles sur fond clair."""
from pathlib import Path
from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon, QPixmap

ASSETS = Path(__file__).resolve().parents[1] / 'assets'
BRAND_SUBTITLE = 'Operational Records & Behavioral Inspection Tool'

def app_icon():
    return QIcon(str(ASSETS / 'orbit.ico'))

def set_wordmark(label, width=190, light=False):
    pixmap = QPixmap(str(ASSETS / ('wordmark_light.png' if light else 'wordmark_dark.png')))
    label.setPixmap(pixmap.scaledToWidth(width, Qt.SmoothTransformation))
    label.setAccessibleName('O.R.B.I.T.')
