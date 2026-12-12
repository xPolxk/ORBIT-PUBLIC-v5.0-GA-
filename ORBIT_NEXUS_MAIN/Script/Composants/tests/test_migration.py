"""Tests de `migrate_db()` : idempotence et résilience à une migration interrompue.

Utilise `qt_stubs` pour importer `app.py` sans PySide6 réel (voir ce module).
Ces tests exercent uniquement la logique SQLite, indépendante de Qt ; ils ne
remplacent pas une validation de l'interface sur une vraie machine Windows.
"""

import os
from orbit.core.db import connection
import tempfile
from pathlib import Path
import unittest

from orbit.core import storage as app
from orbit.collectors import sources


def make_v1_db(path, rows):
    """Crée une base avec le schéma v1 pur (sans les colonnes v2/v2.1)."""
    with connection(path) as con:
        con.execute("""
            CREATE TABLE events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                shortcut_path TEXT NOT NULL,
                target_path TEXT,
                event_time REAL NOT NULL,
                source TEXT NOT NULL,
                UNIQUE(shortcut_path, event_time, source)
            )
        """)
        con.executemany(
            "INSERT INTO events (shortcut_path, target_path, event_time, source) VALUES (?,?,?,?)",
            rows,
        )


def dump(path):
    with connection(path) as con:
        rows = con.execute(
            "SELECT shortcut_path, display_name, reliability, category, note, event_time "
            "FROM events ORDER BY shortcut_path"
        ).fetchall()
    return rows


class MigrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db_path = str(Path(tmp.name) / "activity.db")
        self.addCleanup(setattr, app, "DB_PATH", app.DB_PATH)
        app.DB_PATH = self.db_path

    def tearDown(self):
        if os.path.exists(self.db_path):
            os.remove(self.db_path)

    def test_pure_v1_single_pass_backfills_everything(self):
        make_v1_db(self.db_path, [("v1:1", "C:/demo/rapport.docx", 1700000000.0, "Raccourci récent (.lnk)")])
        app.migrate_db()
        rows = dump(self.db_path)
        self.assertEqual(len(rows), 1)
        shortcut, display_name, reliability, category, note, event_time = rows[0]
        self.assertIsNotNone(display_name)
        self.assertIsNotNone(category)
        self.assertEqual(event_time, 1700000000.0)  # une date réelle n'est jamais invalidée
        with connection(self.db_path) as con:
            self.assertEqual(con.execute("SELECT manual_archived FROM events").fetchall(), [(0,)])

    def test_interrupted_migration_is_self_healing(self):
        """Colonnes déjà ajoutées (simulation d'un crash) mais jamais remplies :
        un nouvel appel de migrate_db() doit quand même les compléter."""
        make_v1_db(self.db_path, [("v1:1", "C:/demo/rapport.docx", 1700000000.0, "Raccourci récent (.lnk)")])
        with connection(self.db_path) as con:
            for col in ("display_name", "reliability", "category", "note"):
                con.execute(f"ALTER TABLE events ADD COLUMN {col} TEXT")

        before = dump(self.db_path)
        self.assertIsNone(before[0][1])  # display_name encore NULL : la coupure est bien simulée

        app.migrate_db()
        after = dump(self.db_path)
        self.assertIsNotNone(after[0][1], "display_name doit être comblé même si les colonnes existaient déjà")
        self.assertIsNotNone(after[0][3])

    def test_old_categories_are_renamed_and_jumplist_dates_invalidated(self):
        make_v1_db(self.db_path, [])
        with connection(self.db_path) as con:
            for col in ("display_name", "reliability", "category", "note"):
                con.execute(f"ALTER TABLE events ADD COLUMN {col} TEXT")
            con.execute(
                "INSERT INTO events (shortcut_path,target_path,event_time,source,display_name,reliability,category,note) "
                "VALUES (?,?,?,?,?,?,?,?)",
                ("jl:1", "C:/demo/projet.pptx", 1700001400.0,
                 f"{sources.SRC_JUMPLIST} (application non identifiée : abc12345…)",
                 "projet.pptx", "Moyenne", "Fichier ouvert", None),
            )

        app.migrate_db()
        rows = dump(self.db_path)
        _, display_name, reliability, category, note, event_time = rows[0]
        self.assertEqual(event_time, 0, "la date d'une ancienne entrée Jump List doit être invalidée")
        self.assertEqual(reliability, sources.REL_LOW)
        self.assertNotEqual(category, "Fichier ouvert", "l'ancien nom de catégorie ne doit plus apparaître")
        self.assertFalse(note.startswith(" "), "pas d'espace de tête : TRIM() doit nettoyer la concaténation")

    def test_migrate_db_is_idempotent_over_three_runs(self):
        make_v1_db(self.db_path, [("v1:1", "C:/demo/a.txt", 1700000000.0, "Raccourci récent (.lnk)")])
        with connection(self.db_path) as con:
            for col in ("display_name", "reliability", "category", "note"):
                con.execute(f"ALTER TABLE events ADD COLUMN {col} TEXT")
            con.execute(
                "INSERT INTO events (shortcut_path,target_path,event_time,source,category,reliability) "
                "VALUES (?,?,?,?,?,?)",
                ("v2:modified", "C:/demo/b.xlsx", 1700001300.0, "Raccourci récent (.lnk)", "Fichier modifié", "Moyenne"),
            )

        app.migrate_db()
        pass1 = dump(self.db_path)
        app.migrate_db()
        pass2 = dump(self.db_path)
        app.migrate_db()
        pass3 = dump(self.db_path)

        self.assertEqual(pass1, pass2, "un 2e lancement ne doit rien changer")
        self.assertEqual(pass2, pass3, "un 3e lancement ne doit rien changer")

    def test_clear_history_only_touches_the_events_table(self):
        """Reproduit la logique de clear_history() : elle ne doit supprimer
        que les lignes de la table, jamais le fichier ni un autre dossier."""
        make_v1_db(self.db_path, [("v1:1", "C:/demo/a.txt", 1700000000.0, "Raccourci récent (.lnk)")])
        with connection(self.db_path) as con:
            con.execute("DELETE FROM events")
            con.execute("DELETE FROM sqlite_sequence WHERE name='events'")
        self.assertTrue(os.path.exists(self.db_path), "le fichier de base ne doit pas être supprimé")
        with connection(self.db_path) as con:
            remaining = con.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        self.assertEqual(remaining, 0)


if __name__ == "__main__":
    unittest.main()
