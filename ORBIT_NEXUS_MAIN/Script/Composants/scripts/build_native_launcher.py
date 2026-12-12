"""Reproduce the Windows x64 launcher using LLVM clang/lld, no Windows SDK."""
import argparse
import struct
import subprocess
import sys
import tempfile
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path: sys.path.insert(0,str(ROOT))
from scripts.native_launcher import SOURCE, SHA256
from scripts.odk_core.report import file_hash


def icon_resource(ico):
    _,typ,count=struct.unpack_from('<HHH',ico)
    if typ!=1 or not 1<=count<=256: raise ValueError('ICO invalide')
    def res(typ,name,data):
        return struct.pack('<IIHHHHIHHII',len(data),32,0xffff,typ,0xffff,name,0,0x1030,0x409,0,0)+data+b'\0'*((-len(data))%4)
    raw=struct.pack('<IIHHHHIHHII',0,32,0xffff,0,0xffff,0,0,0,0,0,0)
    group=struct.pack('<HHH',0,1,count)
    for i in range(count):
        entry=ico[6+i*16:22+i*16];size,off=struct.unpack_from('<II',entry,8)
        if off+size>len(ico): raise ValueError('ICO tronqué')
        raw+=res(3,i+1,ico[off:off+size]);group+=entry[:12]+struct.pack('<H',i+1)
    return raw+res(14,1,group)


def build(output):
    with tempfile.TemporaryDirectory() as t:
        d=Path(t)
        # SOURCE starts with a newline from the Python literal; original C did not.
        (d/'launcher.c').write_bytes(SOURCE.lstrip('\n').encode('utf-8'))
        (d/'icon.res').write_bytes(icon_resource((ROOT/'orbit/assets/orbit.ico').read_bytes()))
        (d/'kernel.def').write_text('LIBRARY KERNEL32.dll\nEXPORTS\nGetModuleFileNameW\nGetCommandLineW\nCreateProcessW\nCloseHandle\nExitProcess\nWaitForSingleObject\nGetExitCodeProcess\n',encoding='ascii')
        (d/'user.def').write_text('LIBRARY USER32.dll\nEXPORTS\nMessageBoxW\n',encoding='ascii')
        for lib in ('kernel','user'):
            subprocess.run(['lld-link','/lib',f'/def:{lib}.def','/machine:x64',f'/out:{lib}.lib'],cwd=d,check=True)
        subprocess.run(['clang','--target=x86_64-pc-windows-msvc','-Oz','-fno-stack-protector','-ffreestanding','-fno-builtin','-c','launcher.c','-o','launcher.obj'],cwd=d,check=True)
        subprocess.run(['lld-link','/entry:entry','/subsystem:windows','/nodefaultlib','/machine:x64','/dynamicbase','/nxcompat','/timestamp:0','/out:ORBIT.exe','launcher.obj','icon.res','kernel.lib','user.lib'],cwd=d,check=True)
        digest=file_hash(d/'ORBIT.exe')
        if digest!=SHA256: raise ValueError('Binaire différent de la référence embarquée : '+digest)
        with output.open('xb') as f: f.write((d/'ORBIT.exe').read_bytes())
    print(digest)

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('output',type=Path);build(p.parse_args().output.resolve())
