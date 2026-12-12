"""Frozen runtime: active immutable payload or explicit isolated candidate probe."""
import ctypes
import runpy
import sys
from pathlib import Path
from scripts.rd_modulaire import payload

# PyInstaller analysis also visits every orbit module through the spec.
if __name__ == '_orbit_dependency_analysis_only_':
    from orbit.ui import main
    from orbit import selftest


def invocation(root, args):
    if len(args) == 4 and args[0] == '--rd-payload' and args[2] == '--selftest':
        report = Path(args[3])
        if not report.is_absolute() or report.exists():
            raise ValueError('Rapport autotest non exclusif.')
        return payload.resolve(root, args[1]), ['--selftest', str(report)]
    if not args and root.name == 'ORBIT_RUNTIME':
        return payload.resolve(root), []
    raise ValueError('Mode de lancement non autorisé.')


def launch(root, args):
    path, app_args = invocation(root, args)
    if any(n == 'orbit' or n.startswith('orbit.') for n in sys.modules):
        raise RuntimeError('Modules ORBIT déjà chargés.')
    sys.dont_write_bytecode = True
    if root.name == 'ORBIT_RUNTIME':
        sys._orbit_program_root = str(root.parent)
    # Keep frozen dependency paths, exclude working directory and source checkout.
    excluded = {Path.cwd().resolve(), root.parent, root, path}
    # The frozen importer may need its own root if the bootloader uses this path.
    internal = Path(getattr(sys, '_MEIPASS', root/'_internal')).resolve()
    sys.path[:] = [str(path)] + [p for p in sys.path if p and
        (Path(p).resolve() == internal or Path(p).resolve() not in excluded)]
    sys.argv = [str(path/'app.py'), *app_args]
    runpy.run_path(str(path/'app.py'), run_name='__main__')
    return 0


def main():
    if not getattr(sys, 'frozen', False):
        return 2
    root = Path(sys.executable).resolve().parent
    args = sys.argv[1:]
    try:
        return launch(root, args)
    except (OSError, ValueError, RuntimeError, SyntaxError) as exc:
        if not args:
            try:
                ctypes.windll.user32.MessageBoxW(None, 'Runtime ou payload invalide. Relancez SETUP_MODULAIRE.bat.', 'O.R.B.I.T.', 0x10)
            except (OSError, AttributeError):
                pass
        return 2


if __name__ == '__main__':
    sys.exit(main())
