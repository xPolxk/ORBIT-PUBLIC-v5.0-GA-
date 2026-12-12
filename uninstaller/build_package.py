"""Package the original MAIN without recompiling ORBIT; only the uninstaller is new."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import shutil
import sys
import tempfile
import zipfile

BASE=Path(__file__).resolve().parents[1]
ORIGINAL=BASE/'ORBIT_GA_FINALISATION/ORBIT_v5.0.0-RC3_NEXUS_MAIN_ODK_1.4.18_CANDIDAT_GA.zip'
EXPECTED='cb36f66ddf819e2b7f4002ae9d2dd1fe576ec271cfbca7b763589f6b9de02a15'
NAME='ORBIT_5.0.1_NEXUS_CANDIDAT.zip'
MANIFEST='Script/PUBLIC_MANIFEST.json'
def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()
def patch(p,old,new):
    raw=p.read_bytes()
    if raw.count(old)!=1: raise RuntimeError('Original source contract changed: '+p.name)
    p.write_bytes(raw.replace(old,new,1))
def build(exe,go_license,out):
    if sha(ORIGINAL)!=EXPECTED: raise ValueError('Original ZIP hash mismatch')
    if exe.read_bytes()[:2]!=b'MZ': raise ValueError('Windows executable required')
    out.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        base=Path(tmp)
        with zipfile.ZipFile(ORIGINAL) as z:
            seen=set()
            for item in z.infolist():
                p=PurePosixPath(item.filename)
                if p.is_absolute() or '..' in p.parts or '\\' in item.filename or ':' in item.filename or p.parts[0]!='ORBIT_NEXUS_MAIN' or item.filename.casefold() in seen:
                    raise ValueError('Unexpected original path')
                seen.add(item.filename.casefold())
            if z.testzip() is not None: raise ValueError('Corrupt original')
            z.extractall(base)
        root=base/'ORBIT_NEXUS_MAIN'
        comp=root/'Script/Composants'
        before={p.relative_to(root).as_posix():sha(p) for p in root.rglob('*') if p.is_file()}
        # Keep the original application, all native binaries, tests and ODK untouched.
        layout=comp/'scripts/public_release/layout.py'
        patch(layout,b"name=='Setup.exe'",b"name in ('Setup.exe','Uninstall.exe')")
        patch(layout,b"    for name,value in files.items():",b"    if data.get('candidate')=='PUBLIC-5.0.1-CANDIDATE' and not {'Uninstall.exe','Script/Launchers/Splash.exe'}<=set(files): raise ValueError('Desinstallateur ou splash absent.')\n    for name,value in files.items():")
        shutil.copyfile(exe,root/'Uninstall.exe')
        # Preserve source availability without changing the engine or ODK sources.
        src=root/'Docs/Source-Uninstall';src.mkdir()
        for name in ('policy.go','main_windows.go','policy_windows_test.go','build_package.py'):
            shutil.copyfile(BASE/'uninstaller'/name,src/name)
        shutil.copyfile(BASE/'LICENSE',root/'Docs/Licence-ORBIT-MIT.txt')
        shutil.copyfile(go_license,root/'Docs/Licence-Go-Uninstall.txt')
        guide=root/'Read me/Bienvenue.txt'
        with guide.open('a',encoding='utf-8') as f:
            f.write('\n\nMISE A JOUR 5.0.1 — CANDIDAT DESINSTALLATION\nOuvrez Uninstall.exe a la racine apres avoir quitte ORBIT et ODK. Choisissez standard (AppData conserve) ou complete (donnees ORBIT de ce compte, y compris les bases configurees reconnues, avec confirmation distincte). Le dossier entier et ses rapports ODK sont retires dans les deux modes : sauvegardez ce que vous souhaitez conserver. Les elements sont envoyes a la corbeille lorsque Windows le permet. Les exports manuels ailleurs, historiques des navigateurs et journaux Windows ne sont jamais effaces. Les fichiers inconnus, verrouilles ou lies peuvent empecher le retrait automatique. Aucun administrateur ni Python externe n\'est requis pour Uninstall.exe. Setup et application restent identiques au MAIN candidat GA ; Python peut toujours etre necessaire pour la preparation initiale. Version interne de l application inchangee. Cette mise a jour n est pas une validation GA.\n')
        # Historical ODK qualification manifest is deliberately left intact; it is not
        # evidence of tests on this modified packaging/harness.
        (root/'Docs/Qualification desinstallation.txt').write_text('5.0.1 candidat : tests unitaires Windows du plan de retrait et compilation Uninstall.exe en CI. Parcours interactif et mise a la corbeille reelle, compte standard, suppression des raccourcis et verification de l absence de regressions en VM restent a qualifier. Le manifeste ODK historique concerne le MAIN original, pas ce paquet modifie. Les binaires ne sont pas signes.\n',encoding='utf-8')
        entries={p.relative_to(root).as_posix():{'bytes':p.stat().st_size,'sha256':sha(p)} for p in sorted(root.rglob('*')) if p.is_file() and p.relative_to(root).as_posix()!=MANIFEST}
        (root/MANIFEST).write_text(json.dumps({'format':1,'candidate':'PUBLIC-5.0.1-CANDIDATE','files':entries},ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        allowed={MANIFEST,'Read me/Bienvenue.txt','Script/Composants/scripts/public_release/layout.py'}
        changed={n for n,h in before.items() if not (root/n).is_file() or sha(root/n)!=h}
        if changed!=allowed: raise RuntimeError('Unexpected changes to MAIN: '+str(changed))
        sys.path.insert(0,str(comp))
        sys.dont_write_bytecode=True
        from scripts.public_release.layout import inventory,create_destination
        from scripts.public_release.privacy_gate import scan_tree
        if inventory(root)!=entries: raise RuntimeError('Inventory mismatch')
        count,findings=scan_tree(root)
        if findings: raise RuntimeError('Privacy gate refused package: '+repr(findings))
        # Verify that Setup's own copy mechanism includes the new executable.
        destination=base/'copie test'
        create_destination(root,destination)
        if sha(destination/'Uninstall.exe')!=sha(exe): raise RuntimeError('Setup copy lost Uninstall.exe')
        # Never ship local test copy, Python caches or private reports.
        archive=out/NAME
        with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED,compresslevel=7) as z:
            for p in sorted(root.rglob('*')):
                if '__pycache__' in p.parts: raise RuntimeError('Unexpected bytecode cache')
                name=root.name+'/'+p.relative_to(root).as_posix()
                if p.is_dir(): z.writestr(name+'/',b'')
                else: z.write(p,name)
        with zipfile.ZipFile(archive) as z:
            if z.testzip() is not None: raise RuntimeError('ZIP CRC failed')
            for n,e in entries.items():
                b=z.read(root.name+'/'+n)
                if len(b)!=e['bytes'] or hashlib.sha256(b).hexdigest()!=e['sha256']: raise RuntimeError('ZIP hash mismatch')
        (out/'SHA256.txt').write_text(sha(archive)+'  '+NAME+'\n',encoding='ascii')
        (out/'AUDIT.json').write_text(json.dumps({'status':'CANDIDAT_NON_GA','original_sha256':EXPECTED,'zip_sha256':sha(archive),'uninstaller_sha256':sha(exe),'original_files':len(before),'unchanged_original_files':len(before)-len(changed),'changed_original_files':sorted(changed),'files_verified':len(entries),'setup_copy':'OK','real_uninstall_vm':'NON_EXECUTE','signing':'NON_SIGNE'},indent=2),encoding='utf-8')
        print('Package verified:',len(entries),'files; original changes:',sorted(changed))
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('exe',type=Path);p.add_argument('go_license',type=Path);p.add_argument('output',type=Path);a=p.parse_args();build(a.exe.resolve(),a.go_license.resolve(),a.output.resolve())
