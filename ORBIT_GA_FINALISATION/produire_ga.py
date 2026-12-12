"""Local Windows release driver. Never publishes or modifies ORBIT sources."""
from pathlib import Path, PurePosixPath
from email.parser import BytesParser
import hashlib, json, os, platform, shutil, stat, subprocess, sys, tempfile, zipfile

BASE=Path(__file__).resolve().parent
SOURCE='ORBIT_v5.0.0-RC3_NEXUS_MAIN_ODK_1.4.18_CANDIDAT_GA.zip'
EXPECTED='cb36f66ddf819e2b7f4002ae9d2dd1fe576ec271cfbca7b763589f6b9de02a15'
ROOT='ORBIT_NEXUS_MAIN'

def sha(p):
    with p.open('rb') as f: return hashlib.file_digest(f,'sha256').hexdigest()

def extract_checked(zpath, dest):
    with zipfile.ZipFile(zpath) as z:
        names=set(); roots=set()
        for i in z.infolist():
            name=i.filename.rstrip('/'); p=PurePosixPath(name)
            if not name or p.is_absolute() or p.as_posix()!=name or '\\' in name or ':' in name or any(x in ('.','..') or x.endswith(('.', ' ')) or x.split('.')[0].casefold() in {'con','prn','aux','nul',*(f'com{k}' for k in range(1,10)),*(f'lpt{k}' for k in range(1,10))} for x in p.parts): raise ValueError('Chemin ZIP invalide')
            if name.casefold() in names or stat.S_ISLNK(i.external_attr>>16): raise ValueError('Doublon ou lien ZIP')
            names.add(name.casefold()); roots.add(p.parts[0])
        if len(roots)!=1 or z.testzip() is not None: raise ValueError('Archive invalide')
        z.extractall(dest)
    return dest/next(iter(roots))

def audit(candidate):
    # The producer's manifest must cover every regular file in the clean archive.
    with zipfile.ZipFile(candidate) as z:
        names=z.namelist(); root=names[0].split('/')[0]+'/'
        entries={i.filename[len(root):]:i for i in z.infolist() if not i.is_dir()}
        m=json.loads(z.read(root+'Script/PUBLIC_MANIFEST.json'))['files']
        if set(entries)!=set(m)|{'Script/PUBLIC_MANIFEST.json'}: raise ValueError('Inventaire autonome incomplet')
        for n, v in m.items():
            with z.open(entries[n]) as f: actual=hashlib.file_digest(f,'sha256').hexdigest()
            if actual!=v['sha256'] or entries[n].file_size!=v['bytes']: raise ValueError('Empreinte autonome invalide')
        packages=[]
        for n in sorted(entries):
            if not n.startswith('Script/Wheels/') or not n.endswith('.whl'): continue
            with tempfile.SpooledTemporaryFile(max_size=8*1024*1024) as tmp:
                with z.open(entries[n]) as src: shutil.copyfileobj(src,tmp)
                tmp.seek(0)
                with zipfile.ZipFile(tmp) as w:
                    metadata=[x for x in w.namelist() if x.endswith('.dist-info/METADATA')]
                    if len(metadata)!=1: raise ValueError('Métadonnées de roue invalides')
                    msg=BytesParser().parsebytes(w.read(metadata[0]),headersonly=True)
                    notices=[x for x in w.namelist() if not x.endswith('/') and any(k in x.rsplit('/',1)[-1].lower() for k in ('license','licence','copying','notice','copyright'))]
                    packages.append({'name':msg.get('Name'),'version':msg.get('Version'),'wheel':n.rsplit('/',1)[-1],'sha256':m[n]['sha256'],'license_expression':msg.get('License-Expression'),'license_declared':str(msg.get('License',''))[:1000],'license_files':notices})
        if not packages or 'Script/Python/LICENSE.txt' not in entries or not any(n.startswith('Script/RuntimeSeed/') for n in entries): raise ValueError('Composants autonomes manquants')
    return {'status':'CANDIDAT_A_QUALIFIER','sha256':sha(candidate),'files_verified':len(m),'wheels':packages,'python_license_present':True,'manual_license_review_required':True,'clean_windows_offline_required':True,'authenticode':'non verifie / lanceurs non signes dans le candidat source'}

def main():
    if os.name!='nt' or platform.machine().lower() not in ('amd64','x86_64') or sys.maxsize<=2**32 or sys.version_info<(3,11): raise RuntimeError('Windows x64 et CPython 3.11+ requis sur le producteur.')
    src=BASE/SOURCE
    if sha(src)!=EXPECTED: raise ValueError('Le candidat source ne correspond pas au SHA-256 approuve.')
    home=Path(sys.base_prefix)
    if sys.prefix!=sys.base_prefix: raise ValueError('Lancer depuis un CPython de base, pas un venv.')
    if not (home/'LICENSE.txt').is_file(): raise ValueError('Licence CPython manquante.')
    out=BASE/'RESULTATS_GA'
    out.mkdir(exist_ok=True)
    target=out/'ORBIT_5.0_NEXUS_AUTONOME_CANDIDAT.zip'
    report=out/'AUDIT_AUTONOME.json'
    if target.exists() or report.exists(): raise FileExistsError('Resultats existants : les archiver avant de recommencer.')
    with tempfile.TemporaryDirectory(prefix='orbit-ga-') as tmp:
        work=Path(tmp); root=extract_checked(src,work)
        if root.name!=ROOT: raise ValueError('Racine source inattendue.')
        producer=root/'Script/Composants/scripts/public_release/standalone.py'
        staged=work/'candidate.zip'
        subprocess.run([sys.executable,'-I','-X','utf8',str(producer),'--python-home',str(home),'--output',str(staged)],cwd=root,check=True)
        evidence=audit(staged)
        evidence.update(source_zip_sha256=EXPECTED,python_version=platform.python_version(),windows_build=platform.version())
        with target.open('xb') as f, staged.open('rb') as s: shutil.copyfileobj(s,f)
        if sha(target)!=evidence['sha256']: raise ValueError('Copie de sortie alteree.')
        with report.open('x',encoding='utf-8') as f: json.dump(evidence,f,indent=2,ensure_ascii=False)
        (out/'SHA256.txt').write_text(evidence['sha256']+'  '+target.name+'\n',encoding='ascii')
    print('Candidat autonome produit et manifeste verifie. Qualification hors ligne et licences restantes. Aucun envoi effectue.')

if __name__=='__main__':
    try: main()
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError,zipfile.BadZipFile) as exc:
        print('Production refusee :',exc,file=sys.stderr);sys.exit(1)
