"""Prepare diagnostics on demand, never inside the installation fast path."""
import sys
import os
import subprocess
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path: sys.path.insert(0,str(ROOT))
from scripts import setup_modular as modular
from scripts.build_windows import build_lock
from scripts.odk_core.process import exclusive


def main():
    if os.name!='nt' or sys.version_info<(3,11):
        print('Windows et Python 3.11+ requis pour ODK.'); return 2
    if sys.argv[1:] in (['--export-portable'],['--export-portable-complet'],['--export-verifie']):
        try:
            from scripts.odk_core.config import REPORT
            from scripts.odk_core.report import read_comparison_reference
            with exclusive(ROOT),build_lock(ROOT):
                report=read_comparison_reference(ROOT/REPORT)
                if report is None: raise ValueError('Rapport ODK local absent.')
                if sys.argv[1:]==['--export-verifie']:
                    from scripts.release_candidate import publish
                    output=publish(ROOT,report)
                else:
                    modular.authorize_odk_export(ROOT,report)
                    output=modular.export_runtime(ROOT,include_odk=sys.argv[1:]==['--export-portable-complet'])
            print('Archive portable qualifiée : '+output.name); return 0
        except (OSError,ValueError,TypeError,KeyError,RuntimeError,subprocess.SubprocessError) as exc:
            print('Export refusé : '+str(exc)); return 1
    if any(arg in ('--version','--help','-h') for arg in sys.argv[1:]):
        return subprocess.call([sys.executable,ROOT/'scripts'/'odk.py',*sys.argv[1:]],cwd=ROOT,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    try:
        with exclusive(ROOT),build_lock(ROOT):
            # This log is local; no paths or raw output in the shared report.
            with open(os.devnull,'w',encoding='utf-8') as log:
                python=modular.prepare_python(ROOT,log)
        return subprocess.call([python,'-X','utf8',ROOT/'scripts'/'odk.py',*sys.argv[1:]],cwd=ROOT,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as exc:
        print('Préparation ODK refusée : '+str(exc)); return 1

if __name__=='__main__': sys.exit(main())
