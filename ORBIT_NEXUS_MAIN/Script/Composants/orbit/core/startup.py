"""Local startup preparation, independent of Qt and collectors."""
from dataclasses import dataclass
from pathlib import Path
from orbit.core import storage, chrome_sync
from orbit.collectors import sources


class StorageUnavailable(FileNotFoundError):
    pass


@dataclass(frozen=True)
class Selection:
    path: Path | None = None  # None = explicitly confirmed default for session


@dataclass(frozen=True)
class Prepared:
    temporary: bool
    rules: object
    idle_minutes: int
    chrome: chrome_sync.Settings
    chrome_valid: bool
    watched_directories: tuple[str, ...]


def chrome_configuration():
    try:
        return chrome_sync.load(storage.DATA_DIR),True
    except (OSError,ValueError,TypeError):
        return chrome_sync.Settings(),False


def prepare(selection=None):
    previous=storage.DB_PATH
    try:
        if selection is None:
            try:
                existing=storage.load_storage_path()
            except FileNotFoundError as exc:
                raise StorageUnavailable(str(exc)) from exc
        elif selection.path is None:
            storage.DB_PATH=storage.DATA_DIR/'activity.db'
            existing=None
        else:
            candidate=selection.path
            if candidate.name!='activity.db' or not candidate.is_file():
                raise StorageUnavailable('Choisissez un fichier activity.db existant.')
            storage.backup_info(candidate)
            storage.DB_PATH=candidate
            existing=candidate
        # The default may be created only if it was absent at preparation.
        if existing is None and storage.DB_PATH.is_file():
            existing=storage.DB_PATH
        rules=sources.Rules.parse(storage.read_privacy_rules())
        idle=storage.read_idle_minutes()
        config,valid=chrome_configuration()
        storage.ensure_db(existing)
        dirs=tuple(sources.watched_directories())
        return Prepared(selection is not None,rules,idle,config,valid,dirs)
    except BaseException:
        storage.DB_PATH=previous
        raise
