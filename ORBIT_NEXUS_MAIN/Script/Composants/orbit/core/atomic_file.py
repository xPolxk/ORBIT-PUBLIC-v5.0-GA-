"""Publish text configuration without leaving private partial files on ordinary failure."""
import os
import tempfile
from pathlib import Path


def atomic_text(path, text):
    path = Path(path)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                         prefix='.orbit-config-', suffix='.tmp', delete=False) as stream:
            temp = Path(stream.name)
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    except BaseException as exc:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError as cleanup:
                # Preserve the publication error; never hide incomplete cleanup.
                exc.add_note('Nettoyage de la configuration temporaire impossible : ' + type(cleanup).__name__)
        raise
