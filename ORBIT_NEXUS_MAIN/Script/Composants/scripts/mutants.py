"""36 mutations de Claude, testées dans des copies temporaires isolées."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
ROOT=Path(__file__).resolve().parents[1]
SURVIVORS={2,5,6,12,14,21,24,33}
M = [('core/usage.py', 'MAX_GAP = 2.5', 'MAX_GAP = 250.0', 'usage: tolérance max entre deux échantillons'),
 ('core/usage.py',
  'abs(wall_gap-elapsed) <= 0.25',
  'abs(wall_gap-elapsed) <= 250',
  'usage: contrôle horloge civile (veille/saut)'),
 ('core/usage.py', 'len(self.pending) >= 15', 'len(self.pending) >= 1500', 'tampon: borne 15 échantillons'),
 ('core/usage.py', 'delay=15', 'delay=15000', 'tampon: borne 15 s'),
 ('core/usage.py', 'self.failed = True', 'self.failed = False', "tampon: drapeau d'échec"),
 ('core/usage.py', 'or dest != self.destination', 'or False', 'tampon: vidage au changement de base'),
 ('core/usage.py',
  'if observation is None or not observation.executable:\n            self.interrupt()\n            return',
  'if observation is None or not observation.executable:\n            return',
  'usage: interruption si observation inconnue'),
 ('core/analytics.py', '0 < end-start <= 2.5', '0 < end-start <= 2500', 'analytics: validation intervalle'),
 ('core/analytics.py', 'end-last[2] <= MAX_SPAN', 'end-last[2] <= 10**9', 'analytics: fusion bornée à 300 s'),
 ('core/controller.py',
  'MAX_LIVE_FAILURES = 5',
  'MAX_LIVE_FAILURES = 500',
  'contrôleur: arrêt après 5 échecs'),
 ('core/controller.py',
  'UNAVAILABLE_SECONDS = 60',
  'UNAVAILABLE_SECONDS = 6000',
  'contrôleur: seuil « indisponible »'),
 ('core/controller.py',
  'self.usage.sample(observation if self.duration_allowed_fn() else None)',
  'self.usage.sample(observation)',
  "contrôleur: filtre d'inactivité"),
 ('core/worker.py',
  'if self.closed or self.busy:\n            return False',
  'if self.closed:\n            return False',
  'worker: un seul travail en vol'),
 ('core/worker.py',
  '        if self.busy:\n            return False  # Never abandon',
  '        if False:\n            return False  # Never abandon',
  'worker: close() refuse si occupé'),
 ('core/chrome_sync.py', 'INTERVAL = 60.0', 'INTERVAL = 0.0', 'chrome: intervalle mini 60 s'),
 ('core/chrome_sync.py', "or host.endswith('.' + d)", 'or False', 'chrome: sous-domaines exclus'),
 ('core/chrome_sync.py',
  "r'Default|Profile [0-9]{1,6}'",
  "r'.*'",
  'chrome: profil restreint à Default/Profile N'),
 ('core/chrome_sync.py',
  'or p.parent.parent != chrome_root()',
  'or False',
  'chrome: History doit être dans User Data'),
 ('collectors/details.py', 'NOT IN (3,4)', 'NOT IN (99)', 'chrome: exclusion sous-cadres'),
 ('collectors/details.py',
  'or u.username is not None or u.password is not None',
  '',
  "chrome: refus des identifiants dans l'URL"),
 ('collectors/details.py',
  'if initial!=_snapshot_state(path):',
  'if False:',
  'chrome: revérification état source (2 occurrences)'),
 ('collectors/details.py',
  'if digests[source]!=_file_digest(source,expected_size=_sig[0]):',
  'if False:',
  'chrome: seconde lecture SHA-256'),
 ('collectors/details.py', 'if not 0 < stamp <= now+300:', 'if False:', 'chrome: dates plausibles'),
 ('collectors/details.py',
  "getattr(info, 'st_file_attributes', 0) & 0x00441400",
  '0',
  'import: refus des points de réanalyse'),
 ('collectors/details.py', 'if any(header):', 'if False:', 'chrome: journal rollback actif'),
 ('collectors/details.py', "'lsass.exe'", "'zzz.exe'", 'processus: lsass essentiel'),
 # The fail-closed name-only branch moved into _folder_path in beta10.
 ('core/privacy.py', 'if candidate is None:\n            return True', 'if candidate is None:\n            return False', 'exclusions: nom seul si dossier exclu'),
 ('core/privacy.py',
  'ntpath.commonpath([folder,candidate])==folder',
  'candidate.startswith(folder)',
  'exclusions: préfixe vs composant de chemin'),
 ('collectors/live.py',
  'if observation is not None and (sources.EXCLUSIONS.excludes(observation.executable) or '
  '(observation.folder and sources.EXCLUSIONS.excludes(observation.folder))):',
  'if False:',
  "live: exclusions appliquées à l'écriture"),
 ('collectors/sources.py',
  "if value.startswith('\\\\\\\\'):\n        return False",
  'if False:\n        return False',
  'sources: refus UNC'),
 ('core/history.py',
  "text.lstrip().startswith(('=', '+', '-', '@'))",
  'False',
  'export: neutralisation formules CSV'),
 ('core/history.py', "target=name=note=''", 'pass', 'export: anonymisation'),
 ('core/db.py', 'mode = "ro" if readonly else "rw"', 'mode = "rw"', 'db: ouverture en lecture seule'),
 ('core/storage.py',
  "if version > SCHEMA_VERSION:\n            raise RuntimeError('Cette base",
  "if False:\n            raise RuntimeError('Cette base",
  'storage: refus schéma futur'),
 ('core/storage.py',
  'if len(existing) >= MAX_MIGRATION_BACKUPS:',
  'if False:',
  'storage: plafond copies de migration'),
 ('core/storage.py', 'if free < required:', 'if False:', 'storage: contrôle espace libre')]


def check(item, *, focused=False):
    n,(rel,old,new,label)=item
    with tempfile.TemporaryDirectory(prefix='orbit-mutant-') as tmp:
        temp=Path(tmp); project=temp/'project'; project.mkdir()
        for folder in ('orbit','tests','scripts','docs'):
            shutil.copytree(ROOT/folder,project/folder,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
        for p in ROOT.iterdir():
            if p.is_file() and p.suffix.lower() in ('.py','.md','.txt','.bat'):
                shutil.copy2(p,project/p.name)
        path=project/'orbit'/rel; content=path.read_text(encoding='utf-8')
        if old not in content: return n,label,'MOTIF ABSENT',''
        path.write_text(content.replace(old,new),encoding='utf-8')
        env=dict(os.environ,PYTHONUTF8='1',PYTHONIOENCODING='utf-8')
        for name in ('LOCALAPPDATA','APPDATA','TEMP','TMP','TMPDIR'):
            loc=temp/name; loc.mkdir(); env[name]=str(loc)
        args=[sys.executable,'-m','unittest','-v','tests.test_audit_292'] if focused else [sys.executable,'scripts/run_tests.py']
        try:
            result=subprocess.run(args,cwd=project,env=env,capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=120)
        except subprocess.TimeoutExpired: return n,label,'TIMEOUT',''
        output=result.stdout+'\n'+result.stderr
        status='SURVIT' if result.returncode==0 else ('DÉTECTÉ' if 'FAILED (' in output else 'INCONCLUSIF')
        return n,label,status,output if status!='DÉTECTÉ' else ''


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--focus',action='store_true',help='Huit mutants survivants et seuls nouveaux tests')
    parser.add_argument('--jobs',type=int,default=1,choices=range(1,5))
    args=parser.parse_args()
    items=[(n,item) for n,item in enumerate(M,1) if not args.focus or n in SURVIVORS]
    with ThreadPoolExecutor(max_workers=args.jobs) as executor:
        results=list(executor.map(lambda item:check(item,focused=args.focus),items))
    for n,label,status,output in results:
        print(f'{n:02d} {status:15s} {label}')
        if status=='INCONCLUSIF': print(output[-1500:])
    detected=sum(row[2]=='DÉTECTÉ' for row in results)
    print(f'{detected}/{len(results)} mutations détectées. Les résultats ne prouvent pas l’absence de bugs.')
    return int(detected!=len(results))

if __name__=='__main__': raise SystemExit(main())
