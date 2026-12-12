"""Mesure facultative de couverture (outil de développement, jamais requis par ORBIT.exe)."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[1]

def main():
    if importlib.util.find_spec('coverage') is None:
        print('Le module de développement coverage est absent. Installez-le volontairement dans un environnement de test, puis relancez. Aucun téléchargement automatique.')
        return 2
    with tempfile.TemporaryDirectory(prefix='orbit-coverage-') as tmp:
        base=Path(tmp); env=dict(os.environ,PYTHONUTF8='1',PYTHONIOENCODING='utf-8',COVERAGE_FILE=str(base/'coverage.data'))
        for name in ('LOCALAPPDATA','APPDATA','TEMP','TMP','TMPDIR'):
            p=base/name; p.mkdir(); env[name]=str(p)
        result=subprocess.run([sys.executable,'-m','coverage','run','--branch','--source=orbit','--concurrency=thread','-m','unittest','discover','-s','tests','-t','.'],cwd=ROOT,env=env)
        if result.returncode: return result.returncode
        for command in (['report','--show-missing'],['json','-o',str(base/'report.json')]):
            result=subprocess.run([sys.executable,'-m','coverage',*command],cwd=ROOT,env=env)
            if result.returncode: return result.returncode
        import json
        data=json.loads((base/'report.json').read_text(encoding='utf-8'))
        files=data['files']; totals=data['totals']
        core=[v['summary'] for k,v in files.items() if k.replace('\\','/').startswith('orbit/core/')]
        print(f"Couverture lignes orbit : {totals['covered_lines']}/{totals['num_statements']} = {100*totals['covered_lines']/totals['num_statements']:.2f} %")
        print(f"Couverture lignes core : {sum(x['covered_lines'] for x in core)}/{sum(x['num_statements'] for x in core)} = {100*sum(x['covered_lines'] for x in core)/sum(x['num_statements'] for x in core):.2f} %")
    return 0

if __name__=='__main__': raise SystemExit(main())
