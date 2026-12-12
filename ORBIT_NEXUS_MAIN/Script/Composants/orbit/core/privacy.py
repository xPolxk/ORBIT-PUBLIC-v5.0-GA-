"""Local, lexical exclusion rules. No filesystem/network access."""
from dataclasses import dataclass
import ntpath
import re


def _folder_path(value):
    """Return a comparable DOS/UNC path, or None for unknown/ambiguous scope.

    This is deliberately lexical: no resolving links, drive aliases or remote
    shares. When folder rules are enabled, uncertainty suppresses collection.
    """
    if not isinstance(value, str) or not value:
        return None
    path = value.replace('/', '\\')
    extended = path.startswith('\\\\?\\')
    if extended:
        path = path[4:]
        if path[:4].casefold() == 'unc\\':
            path = '\\\\' + path[4:]
        elif not re.match(r'^[A-Za-z]:\\', path):
            return None
    if path.startswith(('\\\\.\\', '\\\\?\\')):
        return None
    drive, tail = ntpath.splitdrive(path)
    if re.fullmatch(r'[A-Za-z]:', drive):
        if not tail.startswith('\\'):
            return None
        root_parts = []
    elif drive.startswith('\\\\'):
        root_parts = drive[2:].split('\\')
        if len(root_parts) != 2 or not all(root_parts) or (tail and not tail.startswith('\\')):
            return None
        if not tail:
            path += '\\'
    else:
        return None
    for part in root_parts + tail.split('\\'):
        if not part:
            continue
        if part in ('.', '..'):
            if extended or part in root_parts:
                return None
            continue
        if (part.endswith(('.', ' ')) or re.search(r'~[0-9]+(?:\.|$)', part)
                or any(ord(c) < 32 or c in ':<>"|?*' for c in part)):
            return None
    return ntpath.normpath(path).casefold()


def _application_name(value):
    # Windows normal DOS names ignore trailing dots/spaces; alternate data
    # streams do not change the underlying filename. Do not resolve the path.
    if not isinstance(value, str):
        return ''
    return ntpath.basename(value.rstrip('\\/')).split(':', 1)[0].rstrip(' .').casefold()


@dataclass(frozen=True)
class Rules:
    apps: frozenset[str] = frozenset()
    folders: tuple[str, ...] = ()

    @classmethod
    def parse(cls, text):
        apps, folders = set(), set()
        for raw in text.splitlines():
            line=raw.strip()
            if not line or line.startswith('#'):
                continue
            kind, sep, value=line.partition(':')
            value=value.strip()
            if not sep or not value or '\x00' in value:
                raise ValueError(f'Règle incorrecte : {line}')
            if kind.casefold()=='app':
                if ntpath.basename(value)!=value or not value.casefold().endswith('.exe'):
                    raise ValueError('Utilisez app:nom.exe, sans chemin.')
                apps.add(value.casefold())
            elif kind.casefold()=='dossier':
                folder = _folder_path(value)
                if folder is None:
                    raise ValueError('Utilisez dossier: suivi d’un chemin Windows absolu non ambigu.')
                folders.add(folder)
            else:
                raise ValueError('Type de règle inconnu : app ou dossier attendu.')
        return cls(frozenset(apps),tuple(sorted(folders)))

    def excludes(self, path='', name=''):
        # Most sessions have no exclusions. Avoid repeated normalization of
        # every observed path when no matching rule can possibly apply.
        if self.apps and (_application_name(path) in self.apps or _application_name(name) in self.apps):
            return True
        if not self.folders:
            return False
        candidate = _folder_path(path)
        if candidate is None:
            return True
        for folder in self.folders:
            try:
                if ntpath.commonpath([folder,candidate])==folder:
                    return True
            except ValueError:
                continue
        return False
