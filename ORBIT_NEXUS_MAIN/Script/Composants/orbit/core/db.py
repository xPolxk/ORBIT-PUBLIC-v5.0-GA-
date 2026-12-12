"""Transactions SQLite : fermeture garantie, y compris en cas d'erreur."""
import sqlite3
from contextlib import contextmanager
from pathlib import Path

@contextmanager
def connection(path, *, readonly=False, existing=False, timeout=10):
    if readonly or existing:
        mode = "ro" if readonly else "rw"
        con=sqlite3.connect(Path(path).absolute().as_uri()+'?mode='+mode, uri=True, timeout=timeout)
    else:
        con=sqlite3.connect(path, timeout=timeout)
    try:
        with con:
            yield con
    finally:
        con.close()
