"""Validation locale sur copie : aucun accès SQLite à la base originale.
Le rapport ne contient que des compteurs. Ne jamais lancer en parallèle d'ORBIT.
"""
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MARGIN = 32 * 1024**2


def sidecars(path):
    return [Path(str(path) + suffix) for suffix in ('-wal', '-shm', '-journal')]


def assert_offline(path):
    if any(p.exists() for p in sidecars(path)):
        raise ValueError('Des fichiers de transaction SQLite existent. Quittez ORBIT complètement et choisissez une sauvegarde autonome si nécessaire.')


def digest_file(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024**2), b''):
            digest.update(block)
    return digest.digest()


def copy_offline(source, destination):
    """Ne jamais ouvrir l'original via SQLite, ni écraser un fichier."""
    source, destination = Path(source), Path(destination)
    assert_offline(source)
    before = source.stat()
    if not source.is_file() or before.st_size == 0:
        raise ValueError('Base source absente ou vide.')
    if shutil.disk_usage(destination.parent).free < 2 * before.st_size + MARGIN:
        raise ValueError('Espace libre insuffisant pour la copie de test et sa sauvegarde de migration.')
    with source.open('rb') as original, destination.open('xb') as copy:
        shutil.copyfileobj(original, copy, length=1024**2)
    assert_offline(source)
    after = source.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or digest_file(source) != digest_file(destination):
        raise RuntimeError('La source a changé pendant la copie. Ne pas utiliser cette copie de test.')
    assert_offline(source)


def read_connection(path):
    # mode=ro : aucun fichier vide créé en cas de mauvais chemin.
    return sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True)


def fingerprint(rows):
    digest = hashlib.sha256()
    count = 0
    for row in rows:
        # Encodage non ambigu, sans enregistrer le contenu dans le rapport.
        digest.update(repr(tuple(row)).encode('utf-8', errors='backslashreplace'))
        digest.update(b'\n')
        count += 1
    return count, digest.hexdigest()


def snapshot(path, expected_migration=False):
    from contextlib import closing
    with closing(read_connection(path)) as con:
        if con.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
            raise RuntimeError('Contrôle SQLite de la copie échoué.')
        version = con.execute('PRAGMA user_version').fetchone()[0]
        cols = {r[1] for r in con.execute('PRAGMA table_info(events)')}
        if not {'id','target_path','event_time','source'}.issubset(cols):
            raise ValueError('Schéma historique non reconnu.')
        full = fingerprint(con.execute('SELECT * FROM events ORDER BY id'))
        usage_exists = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='usage_spans'").fetchone()
        usage = fingerprint(con.execute('SELECT * FROM usage_spans ORDER BY id') if usage_exists else [])
        archive = 'manual_archived' if 'manual_archived' in cols else '0'
        changed = 0
        stamp = 'event_time'
        if expected_migration and version == 0:
            # Uniquement les dates anciennes explicitement non probantes.
            where = "(source LIKE 'Jump List%' OR source='Registre RecentDocs') AND event_time<>0"
            changed = con.execute(f'SELECT count(*) FROM events WHERE {where}').fetchone()[0]
            stamp = f'CASE WHEN {where} THEN 0 ELSE event_time END'
        stable = fingerprint(con.execute(f'SELECT id,target_path,source,CAST({stamp} AS REAL),{archive} FROM events ORDER BY id'))
        policy={}
        for table in ('orbit_chrome_policy','orbit_chrome_domains','orbit_chrome_progress'):
            if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():
                policy[table]=fingerprint(con.execute('SELECT * FROM '+table+' ORDER BY 1'))
        return {'version': version, 'full': full, 'usage': usage, 'stable': stable, 'changed': changed, 'policy':policy}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def validate(source, workspace, emit=print):
    """Copie neuve, migration, comparaison, deux relances. Ne retourne pas de données privées."""
    data = Path(workspace) / 'WindowsActivityExplorer'
    data.mkdir()  # espace neuf obligatoire, avant l’import du logger
    from orbit.core import storage
    target = data / 'activity.db'
    copy_offline(source, target)
    initial = snapshot(target, expected_migration=True)
    require(initial['version'] in (0, storage.SCHEMA_VERSION), 'Version source non prise en charge par ce protocole.')
    emit(f"Version initiale : {initial['version']} ; traces : {initial['full'][0]} ; intervalles : {initial['usage'][0]}.")
    previous = storage.DB_PATH
    try:
        storage.DB_PATH = target
        storage.migrate_db()
        final = snapshot(target)
        require(final['version'] == storage.SCHEMA_VERSION, 'Version finale inattendue.')
        require(final['stable'] == initial['stable'], 'Identifiants, dates attendues, cibles, sources ou marques manuelles modifiés de façon inattendue.')
        require(final['usage'] == initial['usage'], 'Intervalles de durée modifiés.')
        require(final['policy'] == initial['policy'], 'Repères de confidentialité Chrome modifiés.')
        backups = list(data.glob(f'activity.db.avant-migration-v{storage.SCHEMA_VERSION}-*.bak'))
        if initial['version'] == 0:
            require(len(backups) == 1, 'Une copie de migration était attendue.')
            saved = snapshot(backups[0])
            require(saved['full'] == initial['full'] and saved['usage'] == initial['usage'] and saved['version'] == 0,
                    'La sauvegarde ne correspond pas à la base avant migration.')
            emit(f"Migration 0→{final['version']} : copie .bak vérifiée ({backups[0].stat().st_size} octets). Dates non probantes invalidées : {initial['changed']}.")
        else:
            require(not backups, 'Sauvegarde inattendue pour une base déjà versionnée.')
            require(final['full'] == initial['full'], 'Une base déjà versionnée a changé.')
            emit('Base déjà versionnée : migration historique non retestée. Vérification du redémarrage uniquement.')
        for _ in range(2):
            storage.migrate_db()
            again = snapshot(target)
            require(again == final, 'Le contenu logique a changé à la relance.')
        require(len(list(data.glob('*.bak'))) == len(backups), 'Copies supplémentaires après relance.')
        emit(f"OK : intégrité, {final['full'][0]} traces, {final['usage'][0]} intervalles, dates attendues et archives conservés ; deux relances identiques.")
    finally:
        storage.DB_PATH = previous
    return target


def default_source(local):
    directory = Path(local) / 'WindowsActivityExplorer'
    config = directory / 'settings.json'
    if config.is_file():
        value = Path(json.loads(config.read_text(encoding='utf-8')).get('db_path', ''))
        if not value.is_absolute() or value.name != 'activity.db':
            raise ValueError('Configuration de stockage non reconnue. Vérifiez le chemin dans O.R.B.I.T.')
        return value
    return directory / 'activity.db'


def fixed_local_path(path):
    import ctypes
    return (path.is_absolute() and not str(path).startswith('\\\\')
            and ctypes.windll.kernel32.GetDriveTypeW(str(path.anchor)) == 3)


def acquire_instance_lock(local):
    # Same lock as the application, before redirecting LOCALAPPDATA.
    from PySide6.QtCore import QLockFile
    lock = QLockFile(str(local / 'WindowsActivityExplorer' / 'orbit-instance.lock'))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        raise RuntimeError('O.R.B.I.T. est ouvert ou son dossier est inaccessible. Quittez depuis l’icône près de l’horloge, puis relancez le validateur.')
    return lock


def write_report(path, lines):
    # Replace the previous report, not any file to which it might be linked.
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                     prefix='validation-', suffix='.tmp', delete=False) as stream:
        stream.write('\n'.join(lines) + '\n')
        temporary = Path(stream.name)
    os.replace(temporary, path)


def run_simple(local, report, source=None, *, check_drive=fixed_local_path,
               lock_factory=acquire_instance_lock, visual=False, retain_copy=True, workspace_root=None):
    from orbit import __version__
    lines = [f'O.R.B.I.T. — validation de copie ({__version__})',
             f'Python {sys.version.split()[0]} ; SQLite {sqlite3.sqlite_version}.']
    def emit(message):
        lines.append(message)
        print(message, flush=True)
    code = 1
    lock = None
    workspace = None
    old_local = os.environ.get('LOCALAPPDATA')
    stage = 'préparation du dossier local'
    try:
        if not check_drive(local):
            raise ValueError('Le dossier utilisateur doit être sur un disque fixe local.')
        stage = 'verrou d’instance : quitter O.R.B.I.T. complètement'
        lock = lock_factory(local)
        stage = 'détection de la base configurée'
        source = Path(source).expanduser() if source is not None else default_source(local)
        if not check_drive(source):
            raise ValueError('Choisissez une base sur un disque fixe local.')
        if not source.is_file():
            raise FileNotFoundError('Base absente. Lancez O.R.B.I.T. une première fois, ou vérifiez le stockage configuré.')
        stage = 'contrôle des transactions SQLite'
        assert_offline(source)
        stage = 'création de la copie isolée'
        root = local / 'ORBIT_VALIDATION' if workspace_root is None else Path(workspace_root)
        if workspace_root is not None and not check_drive(root):
            raise ValueError('Le dossier temporaire de validation doit être sur un disque fixe local.')
        root.mkdir(exist_ok=True)
        workspace = Path(tempfile.mkdtemp(prefix='test-', dir=root))
        # Redirection before importing any application storage or logging code.
        os.environ['LOCALAPPDATA'] = str(workspace)
        stage = 'intégrité et conservation de la copie'
        emit('Base détectée. Vérification automatique sur une copie locale…')
        validate(source, workspace, emit)
        if visual:
            stage = 'lancement facultatif de l’EXE sur la copie'
            if not (ROOT / 'ORBIT.exe').is_file():
                raise FileNotFoundError('ORBIT.exe absent. Lancez SETUP_EXE.')
            print('Fenêtre de test isolée : ne changez pas son emplacement de stockage. Quittez depuis la zone de notification.')
            exit_code = subprocess.run([str(ROOT / 'ORBIT.exe')], cwd=ROOT, env=os.environ.copy()).returncode
            emit(f'Fin de processus EXE : code {exit_code}. Ce code ne valide pas le rendu ni la collecte.')
            require(exit_code == 0, 'Le processus de test a signalé un échec.')
        else:
            emit('Journal Win32 et interface : à tester manuellement. Aucun EXE lancé par ce test.')
        code = 0
    except Exception as exc:
        emit(f'RÉSULTAT : ÉCHEC — {stage} ({type(exc).__name__}).')
        print('Détail local :', exc, flush=True)
    finally:
        if old_local is None:
            os.environ.pop('LOCALAPPDATA', None)
        else:
            os.environ['LOCALAPPDATA'] = old_local
        if lock is not None:
            lock.unlock()
    if workspace is not None:
        if not retain_copy:
            import logging
            logger = logging.getLogger('WindowsActivityExplorer.sources')
            for handler in list(logger.handlers):
                filename = getattr(handler, 'baseFilename', None)
                if filename and Path(filename).is_relative_to(workspace):
                    logger.removeHandler(handler); handler.close()
            try:
                shutil.rmtree(workspace)
            except OSError:
                emit('RÉSULTAT : ÉCHEC — copie privée temporaire non supprimée.')
                code = 1
        else:
            print('Copies locales en clair conservées dans :', workspace)
    if code == 0:
        emit('RÉSULTAT : OK — validation de la copie réussie.')
    try:
        write_report(report, lines)
    except OSError as exc:
        print('Impossible d’écrire le rapport :', exc)
        return 1
    print('\nFichier à envoyer à ChatGPT : VALIDATION_RESULTAT.txt (si le validateur est lancé seul).')
    return code


def main():
    if os.name != 'nt':
        print('Ce validateur est destiné à Windows ; les tests Python sont exécutables ailleurs.')
        return 2
    import argparse
    parser = argparse.ArgumentParser(description='Validation automatique sur copie, O.R.B.I.T. fermé.')
    parser.add_argument('--source', type=Path, help='Ancienne sauvegarde autonome à tester (facultatif).')
    parser.add_argument('--visual', action='store_true', help='Ouvrir également l’EXE sur la copie isolée (facultatif).')
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT))
    print('O.R.B.I.T. — Vérification automatique')
    print('Ce test ne modifie pas votre historique. Il conserve une copie locale en clair.')
    return run_simple(Path(os.environ['LOCALAPPDATA']), ROOT / 'VALIDATION_RESULTAT.txt', args.source, visual=args.visual)


if __name__ == '__main__':
    sys.exit(main())
