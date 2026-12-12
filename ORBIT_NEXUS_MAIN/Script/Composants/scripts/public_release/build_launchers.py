"""Reproducible x64 GUI launchers, LLVM clang/lld or clang-cl equivalent."""
import argparse
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
from scripts.build_native_launcher import icon_resource

def build(output, splash=None):
    output=Path(output).resolve(); output.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        d=Path(tmp)
        (d/'icon.res').write_bytes(icon_resource((ROOT/'orbit/assets/orbit.ico').read_bytes()))
        for lib,dll,funcs in [('kernel','KERNEL32','GetModuleFileNameW GetWindowsDirectoryW GetEnvironmentVariableW GetFileAttributesW SearchPathW CreateProcessW CloseHandle ExitProcess'),('user','USER32','MessageBoxW')]:
            (d/f'{lib}.def').write_text(f'LIBRARY {dll}.dll\nEXPORTS\n'+'\n'.join(funcs.split())+'\n',encoding='ascii')
            subprocess.run(['lld-link','/lib',f'/def:{lib}.def','/machine:x64',f'/out:{lib}.lib'],cwd=d,check=True)
        for role,name in enumerate(('Setup.exe','ODK.exe','ORBIT.exe')):
            subprocess.run(['clang','--target=x86_64-pc-windows-msvc','-Oz','-fno-stack-protector','-ffreestanding','-fno-builtin',f'-DROLE={role}','-c',str(ROOT/'scripts/public_release/launcher.c'),'-o','launcher.obj'],cwd=d,check=True)
            subprocess.run(['lld-link','/entry:entry','/subsystem:windows','/nodefaultlib','/machine:x64','/dynamicbase','/nxcompat','/timestamp:0',f'/out:{output/name}','launcher.obj','icon.res','kernel.lib','user.lib'],cwd=d,check=True)

    if splash is not None:
        from scripts.public_release.layout import digest
        if digest(Path(splash))!='ac2561f63f5dc4857db57c56ba9cc8157c833fce3b4acb1debba565ad2a461aa': raise ValueError('Animation approuvée requise.')
        native=ROOT/'scripts/public_release/native_ui'
        subprocess.run([sys.executable,str(native/'render.py')],cwd=native,check=True)
        subprocess.run(['go','build','-trimpath','-ldflags','-H windowsgui -s -w','-o',str(output/'Setup.exe'),'main.go'],cwd=native,env=dict(os.environ,GOOS='windows',GOARCH='amd64',CGO_ENABLED='0'),check=True)
        shutil.copyfile(splash,output/'Splash.exe')

if __name__=='__main__':
    p=argparse.ArgumentParser(); p.add_argument('output',type=Path);p.add_argument('--splash',type=Path,required=True); a=p.parse_args();build(a.output,a.splash)

