"""Point d’entrée unique pour Python et PyInstaller."""
import sys
import os

if __name__ == '__main__':
    if len(sys.argv) in (2,3) and sys.argv[1] == '--selftest':
        from orbit.selftest import run
        from pathlib import Path
        import traceback
        code=1
        try:
            installation_only=(len(sys.argv)==3 and os.environ.get("ORBIT_INSTALL_PROBE") == sys.argv[2])
            code=run(installation_only=True) if installation_only else run()
            details=('Démarrage vérifié : code ' if installation_only else 'Autotest terminé : code ')+str(code)
        except Exception:
            details=traceback.format_exc()
        if len(sys.argv)==3:
            with Path(sys.argv[2]).open('x',encoding='utf-8') as stream:
                stream.write(details+'\n')
        elif sys.stderr is not None:
            print(details,file=sys.stderr)
        sys.exit(code)
    from orbit.ui.main import main
    sys.exit(main())
