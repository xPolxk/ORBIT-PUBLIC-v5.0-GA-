"""Produce an autonomous 5.0.1 candidate from the exact published RC1 ZIP.
Run only on a clean Windows x64 producer. Keep all app and GUI binaries intact.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tempfile
import zipfile
from setup_compact import rebuild_setup, patch_shortcut
from glass_default import patch_workspace_glass

EXPECTED='9e82a16e05b3d910cc198f6f8b3dd6488373e001d9f4cb24baab03c28b591af4'
NAME='ORBIT_5.0.1_NEXUS_AUTONOME_RC5.zip'
MANIFEST='Script/PUBLIC_MANIFEST.json'
SOURCE_ROOT='ORBIT_NEXUS_MAIN'
def digest(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''): h.update(b)
    return h.hexdigest()
def patch(path,old,new):
    s=path.read_text(encoding='utf-8')
    if s.count(old)!=1: raise ValueError('Original producer contract changed: '+path.name)
    path.write_text(s.replace(old,new,1),encoding='utf-8',newline='\n')
def extract(archive,dest,root):
    with zipfile.ZipFile(archive) as z:
        seen=set()
        for i in z.infolist():
            p=PurePosixPath(i.filename)
            if not p.parts or p.parts[0]!=root or '..' in p.parts or p.is_absolute() or '\\' in i.filename or ':' in i.filename or i.filename.casefold() in seen:
                raise ValueError('Unsafe archive path')
            seen.add(i.filename.casefold())
        if z.testzip() is not None: raise ValueError('Invalid ZIP')
        z.extractall(dest)
    return dest/root
def build(source,python_home,output):
    if os.name!='nt' or sys.maxsize<=2**32: raise RuntimeError('Windows x64 required')
    if digest(source)!=EXPECTED: raise ValueError('RC1 ZIP does not match the published digest')
    output.mkdir(parents=True,exist_ok=True)
    target=output/NAME
    # Windows hosted runners may expose TEMP as an 8.3 alias (RUNNER~1).
    # All fixtures and the producer must use one canonical long path, without
    # weakening application path exclusions or skipping tests.
    canonical_temp=Path(tempfile.gettempdir()).resolve(strict=True)
    for name in ('TEMP','TMP','TMPDIR'):
        os.environ[name]=str(canonical_temp)
    tempfile.tempdir=str(canonical_temp)
    print('Canonical Windows temporary directory configured.',flush=True)
    with tempfile.TemporaryDirectory(prefix='orbit-rc2-',dir=canonical_temp) as tmp:
        base=Path(tmp); root=extract(source,base,SOURCE_ROOT)
        comp=root/'Script/Composants'
        inv=json.loads((root/MANIFEST).read_text(encoding='utf-8'))
        original=dict(inv['files'])
        for n,e in original.items():
            p=root/n
            if p.stat().st_size!=e['bytes'] or digest(p)!=e['sha256']: raise ValueError('RC1 component mismatch: '+n)
        producer=comp/'scripts/public_release/standalone.py'
        layout=comp/'scripts/public_release/layout.py'
        patch(producer,"'PUBLIC-BIS.3-AUTONOME'","('PUBLIC-5.0.1-AUTONOME' if 'Uninstall.exe' in original else 'PUBLIC-BIS.3-AUTONOME')")
        patch(layout,"data.get('candidate')=='PUBLIC-5.0.1-CANDIDATE'","data.get('candidate') in ('PUBLIC-5.0.1-CANDIDATE','PUBLIC-5.0.1-AUTONOME')")
        modular=comp/'scripts/setup_modular.py'
        gui=comp/'scripts/public_release/setup_gui.py'
        tests=comp/'tests/test_setup_modular.py'
        setup_src,setup_exe=rebuild_setup(root,patch)
        patch_shortcut(gui)
        glass_paths=patch_workspace_glass(comp,patch)
        # Same-volume staging at the public root, instead of nesting a temporary
        # directory + native-import under Script/Composants. Keep atomic rename.
        patch(modular,"def deploy(root, log, tracker,",'''def import_workspace(root):
    root=Path(root)
    public=root.parent.parent
    if (root.name=='Composants' and root.parent.name=='Script'
            and (public/'Script/PUBLIC_MANIFEST.json').is_file()
            and payload.plain(public,True) and payload.plain(root.parent,True)):
        return public
    return root


def import_path_budget(root, seed):
    """Conservative MAX_PATH guard; no registry write or long-path opt-in."""
    root=Path(root).resolve()
    work=import_workspace(root)
    candidate=work/('.o-'+'x'*8)/'native-import'
    final=root/RUNTIME
    record=payload.read_json(Path(seed)/payload.RUNTIME,2*1024*1024)
    native=record.get('native_files')
    if not isinstance(native,dict):
        raise ValueError('Inventaire runtime invalide.')
    names=payload.inventory(root,source=True)
    tails=[Path(n) for n in native]
    tails.extend(Path(payload.PAYLOADS)/('x'*64)/n for n in [*names,'manifest.json'])
    # The payload's internal .stage temporary path is shorter than its 64-char ID.
    paths=[base/tail for base in (candidate,final) for tail in tails]
    # Count UTF-16 code units, not Python codepoints; reserve directory headroom.
    longest=max((len(str(p).encode('utf-16-le','surrogatepass'))//2 for p in paths),default=0)
    if os.name=='nt' and longest>=248:
        raise ValueError('Chemin ORBIT trop long pour Windows. Choisissez un dossier court, par exemple ORBIT directement dans votre dossier utilisateur. Aucune modification du registre n est requise.')
    return longest


def deploy(root, log, tracker,''')
        patch(modular,"    with tempfile.TemporaryDirectory(prefix='.orbit-modular-',dir=root) as tmp:\n        work=Path(tmp)","    if seed is not None and import_workspace(root)!=root: import_path_budget(root,seed)\n    with tempfile.TemporaryDirectory(prefix='.o-' if seed is not None else '.orbit-modular-',dir=import_workspace(root) if seed is not None else root) as tmp:\n        work=Path(tmp)")
        # Report the precise reason directly in the existing native Setup dialog.
        patch(gui,"    root=dest/'Script/Composants'; emit('backend','Préparation et vérification des composants',0,7)","    root=dest/'Script/Composants'; emit('backend','Préparation et vérification des composants',0,7)\n    if (dest/'Script/RuntimeSeed').is_dir() and not (root/'ORBIT_RUNTIME').exists():\n        from scripts.setup_modular import import_path_budget\n        import_path_budget(root,dest/'Script/RuntimeSeed')")
        # Retain all historical tests. Add a regression for the shorter staging
        # path and the refusal of an overlong final path, independent of registry.
        with tests.open('a',encoding='utf-8') as stream:
            stream.write("""\n\nclass PublicImportPaths(unittest.TestCase):
    def test_public_workspace_and_final_budget(self):
        import json
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as t:
            public=Path(t).resolve()/'ORBIT'
            root=public/'Script/Composants'
            root.mkdir(parents=True)
            (public/'Script/PUBLIC_MANIFEST.json').write_text('{}')
            self.assertEqual(m.import_workspace(root),public)
            seed=public/'Script/RuntimeSeed'; seed.mkdir()
            (seed/payload.RUNTIME).write_text(json.dumps({'native_files':{'ORBIT-RD.exe':'fixture'}}))
            with patch.object(payload,'inventory',return_value={'orbit/ui/main.py':None}):
                self.assertLess(m.import_path_budget(root,seed),248)
            if sys.platform=='win32':
                with patch.object(payload,'inventory',return_value={'orbit/'+('x'*180)+'.py':None}):
                    with self.assertRaisesRegex(ValueError,'Chemin ORBIT trop long'):
                        m.import_path_budget(root,seed)
\n""")
        patch(producer,"prefix='orbit-public-producer-'","prefix='o-'")
        # Keep the native GUI unchanged, exercise the same Python backend and require
        # its genuine success event. Then prepare the actual ODK venv without PyPI.
        patch(producer,"        run(setup_args(receiver),root,env)\n        publish_launcher(receiver)",'''        # Avoid external Python and pip executable discovery; only the Windows
        # system directory and our bundled Python are on PATH for the receiver.
        env['PATH']=os.pathsep.join((str(receiver/'Script/Python'),str(Path(os.environ['SystemRoot'])/'System32'),os.environ['SystemRoot']))
        env['PIP_NO_INDEX']='1'
        env['PIP_FIND_LINKS']=(receiver/'Script/Wheels').resolve().as_uri()
        env['PIP_DISABLE_PIP_VERSION_CHECK']='1'
        result=subprocess.run([str(receiver/'Script/Python/python.exe'),'-I','-u',str(root/'scripts/public_release/setup_gui.py'),'--native-install',str(receiver),'--shortcut'],cwd=root,env=env,check=True,timeout=2400,capture_output=True,text=True,encoding='utf-8')
        print(result.stdout,flush=True)
        events=[json.loads(line) for line in result.stdout.splitlines() if line.startswith('{')]
        if not any(e.get('kind')=='success' and e.get('warning')=='' for e in events): raise ValueError('Native receiver shortcut not confirmed')
        if not (receiver/'ORBIT.exe').is_file(): raise ValueError('Le backend natif n a pas active ORBIT.')
        probe = "import sys,os; from pathlib import Path; sys.path.insert(0,str(Path.cwd())); from scripts import setup_modular as m; f=open(os.devnull,'w',encoding='utf-8'); p=m.prepare_python(Path.cwd(),f,include_odk=True); f.close(); print(p)"
        run([receiver/'Script/Python/python.exe','-I','-c',probe],root,env)
        venv=root/'.build-venv/Scripts/python.exe'
        run([venv,'-I','-c','import PySide6,win32api,psutil,coverage,PyInstaller,tkinter; print("ODK_DEPENDENCIES_OK")'],root,env,120)
        run([venv,root/'scripts/odk_gui_check.py'],root,env,60)
        run([receiver/'Script/Python/python.exe','-I',root/'scripts/odk_entry.py','--version'],root,env,60)
        print('RECEIVER_SETUP_AND_ODK_OK',flush=True)''')
        # Extend the original notice rather than losing the uninstall guidance.
        patch(producer,"        original['Read me/Bienvenue.txt']=",'''        with note.open('a',encoding='utf-8') as stream:
            stream.write("\\n5.0.1 : Uninstall.exe est inclus. Quittez ORBIT et ODK, puis choisissez standard (conservation AppData) ou complete (retrait des donnees ORBIT identifiees de ce compte, avec confirmation). Sauvegardez vos rapports et exports. Les journaux Windows et donnees des navigateurs ne sont pas effaces. Les binaires ne sont pas signes. Le paquet est un candidat de qualification. Pour eviter la limite Windows des chemins, extraire dans un dossier court proche de votre profil utilisateur.\\n")
        original['Read me/Bienvenue.txt']=''')
        for p in (producer,layout,modular,gui,tests,setup_src,setup_exe,*glass_paths):
            n=p.relative_to(root).as_posix()
            inv['files'][n]={'bytes':p.stat().st_size,'sha256':digest(p)}
        (root/MANIFEST).write_text(json.dumps(inv,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        subprocess.run([sys.executable,'-X','utf8',str(producer),'--python-home',str(python_home),'--output',str(target)],cwd=comp,check=True,timeout=3300)
        final=extract(target,base/'audit','ORBIT_PUBLIC_AUTONOME')
        m=json.loads((final/MANIFEST).read_text(encoding='utf-8'))
        files=m['files']
        for n in ('Setup.exe','Uninstall.exe','ODK/ODK.exe','Script/Launchers/ORBIT.exe','Script/Launchers/Splash.exe','Script/Python/python.exe','Script/Python/pythonw.exe','Script/Python/DLLs/_tkinter.pyd','Script/Python/LICENSE.txt','Script/RuntimeSeed/ORBIT-RD.exe'):
            if n not in files: raise ValueError('Missing mandatory component: '+n)
        for n,e in files.items():
            p=final/n
            if p.stat().st_size!=e['bytes'] or digest(p)!=e['sha256']: raise ValueError('Final hash mismatch: '+n)
        changed={n for n,e in original.items() if files.get(n)!=e}
        allowed={'Setup.exe','Script/Composants/scripts/public_release/native_ui/main.go','Read me/Bienvenue.txt','Script/Composants/scripts/public_release/standalone.py','Script/Composants/scripts/public_release/layout.py','Script/Composants/scripts/setup_modular.py','Script/Composants/scripts/public_release/setup_gui.py','Script/Composants/tests/test_setup_modular.py'}
        allowed.update(p.relative_to(root).as_posix() for p in glass_paths)
        if changed!=allowed: raise ValueError('Unexpected changes to RC1: '+str(changed))
        new=set(files)-set(original)
        if any(not n.startswith(('Script/Python/','Script/Wheels/','Script/RuntimeSeed/')) for n in new): raise ValueError('Unexpected packaged files')
        if any(n.casefold().endswith(('/activity.db','/settings.json','/odk_local.log','/modular_local.log')) for n in new): raise ValueError('Private data in runtime')
        for n in ('Script/Python','Script/Wheels','Script/RuntimeSeed'):
            if not any(x.startswith(n+'/') for x in new): raise ValueError('Missing autonomous component')
        wheels=[n for n in new if n.startswith('Script/Wheels/') and n.endswith('.whl')]
        for pkg in ('pyside6_essentials','shiboken6','pywin32','psutil','coverage','pyinstaller'):
            if not any(Path(n).name.lower().startswith(pkg+'-') for n in wheels): raise ValueError('Missing wheel: '+pkg)
        audit={'status':'CANDIDAT_NON_GA','source_sha256':EXPECTED,'zip_sha256':digest(target),'bytes':target.stat().st_size,'files_verified':len(files),'original_files_unchanged':len(original)-len(changed),'modified_original_files':sorted(changed),'wheel_count':len(wheels),'bundled_python':sys.version.split()[0],'runtime_seed':'OK','receiver_setup_and_odk':'OK','setup_compact':'OK','desktop_shortcut':'OK','clean_vm_offline':'NON_EXECUTE','signature':'NON_SIGNE'}
        (output/'AUDIT_AUTONOME.json').write_text(json.dumps(audit,indent=2)+'\n',encoding='utf-8')
        (output/'SHA256.txt').write_text(audit['zip_sha256']+'  '+NAME+'\n',encoding='ascii')
        print(json.dumps(audit,indent=2),flush=True)
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('source',type=Path);p.add_argument('python_home',type=Path);p.add_argument('output',type=Path);a=p.parse_args()
    build(a.source.resolve(),a.python_home.resolve(),a.output.resolve())
