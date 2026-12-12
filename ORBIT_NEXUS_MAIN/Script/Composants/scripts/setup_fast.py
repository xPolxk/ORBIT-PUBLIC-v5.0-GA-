"""Verify a previously qualified binary, never pretend to compile or qualify it.
Run from the same directory; no report is fabricated or overwritten.
"""
import json
import sys
import time
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path: sys.path.insert(0,str(ROOT))
from scripts.odk_core.bundle import ordinary
from scripts.odk_core.config import SETUP_REPORT, BUILD_ID
from scripts.odk_core.report import source_hash, harness_hash, file_hash
from scripts.build_windows import build_lock, is_windows_executable


def read_local(path):
    if not ordinary(path) or path.stat().st_size>1024*1024:
        raise ValueError('Preuve locale non ordinaire.')
    return json.loads(path.read_text(encoding='utf-8'))


def verified(root):
    """Require both ODK receipt and exact executable, source and harness hashes."""
    try:
        report=read_local(root/SETUP_REPORT)
        manifest=read_local(root/BUILD_ID)
        exe=root/'ORBIT.exe'
        if not ordinary(exe) or not is_windows_executable(exe): return False
        if (report.get('mode')!='setup' or report.get('status')!='OK' or report.get('finished') is not True
                or report.get('source_unchanged_during_run') is not True
                or report.get('exe_matches_last_setup') is not True
                or report.get('report_bundle_ready') is not True): return False
        steps=report.get('steps',[])
        if len(steps)!=1 or steps[0].get('id')!='build' or steps[0].get('status')!='OK' or steps[0].get('exit_code')!=0: return False
        before=(source_hash(root),harness_hash(root))
        if before!=(report.get('source_sha256'),report.get('test_suite_sha256')): return False
        sha=file_hash(exe)
        return (sha==report.get('exe_sha256') and manifest=={'source_sha256':before[0],'exe_sha256':sha}
                and before==(source_hash(root),harness_hash(root)))
    except (OSError,ValueError,TypeError,AttributeError,KeyError):
        return False


def main(root=ROOT):
    start=time.monotonic()
    try:
        with build_lock(root):
            if verified(root):
                print(f'EXE déjà qualifié et inchangé : {time.monotonic()-start:.3f} s.')
                print('Aucune recompilation ni nouvelle qualification. Rapport ODK précédent conservé.')
                return 0
    except (OSError,RuntimeError) as exc:
        print(f'Vérification refusée : {exc}')
        return 2
    print('Sources, contrôles ou EXE différents : SETUP complet nécessaire.')
    return 1


if __name__=='__main__': sys.exit(main())
