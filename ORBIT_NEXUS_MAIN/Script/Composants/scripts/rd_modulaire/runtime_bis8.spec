# BIS.6: construction Qt Essentials; exclusions COM demo/tests.
# Build from the project root using the existing Windows venv.
from pathlib import Path
from PyInstaller.utils.hooks import collect_submodules
root=Path(SPECPATH).resolve().parents[1]
# Analysis includes dependencies reached through every application module.
# Runtime payload remains external; the application's own modules are not frozen.
a=Analysis([str(root/'scripts'/'rd_modulaire'/'bootstrap.py')],pathex=[str(root)],
    hiddenimports=collect_submodules('orbit')+collect_submodules('win32com', filter=lambda n: not any(n == x or n.startswith(x+'.') for x in ('win32com.demos','win32com.test','win32com.directsound.test','win32com.servers.test_pycomtest')))+['win32gui','win32process','win32evtlog','win32timezone','win32com.client','pythoncom','pywintypes'],
    binaries=[],datas=[],hookspath=[],runtime_hooks=[],excludes=['win32com.demos','win32com.test','win32com.directsound.test','win32com.servers.test_pycomtest'],noarchive=False)
a.pure=[entry for entry in a.pure if entry[0]!='orbit' and not entry[0].startswith('orbit.')]
pyz=PYZ(a.pure)
exe=EXE(pyz,a.scripts,[],exclude_binaries=True,name='ORBIT-RD',debug=False,strip=False,upx=False,console=False,
    icon=str(root/'orbit'/'assets'/'orbit.ico'))
coll=COLLECT(exe,a.binaries,a.datas,strip=False,upx=False,name='ORBIT-RD')
