"""Préférences d'interface locales dans un INI, jamais dans le registre."""
from PySide6.QtCore import QSettings
from orbit.core import storage


def settings():
    storage.DATA_DIR.mkdir(parents=True, exist_ok=True)
    return QSettings(str(storage.DATA_DIR / 'interface.ini'), QSettings.Format.IniFormat)


def instance_lock_path():
    return str(storage.DATA_DIR / 'orbit-instance.lock')
