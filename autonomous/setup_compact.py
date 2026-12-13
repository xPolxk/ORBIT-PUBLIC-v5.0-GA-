"""Rebuild only the native Setup from its exact approved embedded frames."""
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile

SETUP_SHA='851be6238c6aee14c008827097b094e4e11ce007a4e9f1ef8510b4299fda2ac5'
FRAMES={
'p000.png':(3224000,136997),
'p005.png':(3361024,137058),
'p010.png':(3635296,137163),
'p015.png':(3498112,137153),
'p020.png':(4046944,137524),
'p025.png':(2403616,136611),
'p030.png':(2813664,136750),
'p035.png':(2676928,136718),
'p040.png':(2267136,136459),
'p045.png':(1994272,136407),
'p050.png':(2540256,136643),
'p055.png':(1858080,136174),
'p060.png':(3087200,136783),
'p065.png':(2950432,136761),
'p070.png':(2130688,136437),
'p075.png':(4184480,138766),
'p080.png':(4601568,139162),
'p085.png':(4323264,139132),
'p090.png':(4462400,139152),
'p095.png':(1722400,135667),
'p100.png':(1587200,135191),
's0_0.png':(3772480,137193),
's0_1.png':(3909696,137226),
's2_0.png':(1334208,126445),
's2_1.png':(1460672,126501),
}

SIZE_FN="""func compactSize(dpi uintptr, ww, wh int32) (int32, int32) {
    if dpi == 0 { dpi = 96 }
    scale := 0.8 * float64(dpi) / 96
    // Keep the approved artwork and hit coordinates; cap physical size.
    if scale > 0.95 { scale = 0.95 }
    if s := 0.84 * float64(ww) / W; s < scale { scale = s }
    if s := 0.84 * float64(wh) / H; s < scale { scale = s }
    return int32(W*scale), int32(H*scale)
}

"""
SIZE_TEST="""package main
import "testing"
func TestCompactSize(t *testing.T) {
    for _, c := range []struct{dpi uintptr; w,h,ew,eh int32}{
        {96,1920,1040,614,560},
        {120,1920,1040,729,665},
        {144,1920,1040,729,665},
        {192,1024,720,663,604},
        {96,800,540,497,453},
    } {
        w,h:=compactSize(c.dpi,c.w,c.h)
        if w!=c.ew || h!=c.eh { t.Fatalf("DPI %d area %dx%d: got %dx%d want %dx%d",c.dpi,c.w,c.h,w,h,c.ew,c.eh) }
        if w>c.w || h>c.h { t.Fatal("window exceeds work area") }
    }
}
"""

def rebuild_setup(root, patch):
    setup=root/'Setup.exe'
    src=root/'Script/Composants/scripts/public_release/native_ui/main.go'
    raw=setup.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=SETUP_SHA:
        raise ValueError('Approved Setup binary mismatch')
    patch(src,'func main() {',SIZE_FN+'func main() {')
    patch(src,"""\tscale := float64(dpi) / 96
\tif s := float64(ww-24) / W; s < scale {
\t\tscale = s
\t}
\tif s := float64(wh-24) / H; s < scale {
\t\tscale = s
\t}
\tcw, ch = int32(W*scale), int32(H*scale)""","\tcw, ch = compactSize(dpi, ww, wh)")
    with tempfile.TemporaryDirectory(prefix='o-ui-') as tmp:
        work=Path(tmp); assets=work/'assets'; assets.mkdir()
        (work/'main.go').write_bytes(src.read_bytes())
        (work/'size_test.go').write_text(SIZE_TEST,encoding='utf-8')
        for name,(offset,length) in FRAMES.items():
            png=raw[offset:offset+length]
            if not png.startswith(b'\x89PNG\r\n\x1a\n') or not png.endswith(b'IEND\xaeB\x60\x82'):
                raise ValueError('Invalid approved frame: '+name)
            (assets/name).write_bytes(png)
        env=dict(os.environ,GO111MODULE='off',CGO_ENABLED='0',GOOS='windows',GOARCH='amd64')
        subprocess.run(['go','test','-count=1'],cwd=work,env=env,check=True,timeout=240)
        subprocess.run(['go','build','-trimpath','-ldflags=-H=windowsgui -s -w','-o',str(setup)],cwd=work,env=env,check=True,timeout=240)
        subprocess.run([str(setup),'--selftest-ui'],cwd=root,check=True,timeout=120)
    print('SETUP_COMPACT_SIZE_AND_APPROVED_FRAMES_OK',flush=True)
    return src,setup

SHORTCUT_FN='''def create_shortcut(exe, *, desktop=None):
    """Use the Windows inbox COM host, not a build-only Python dependency."""
    exe=Path(exe).resolve(strict=True)
    ps=Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'
    env=dict(os.environ,ORBIT_LINK_TARGET=str(exe),ORBIT_LINK_DESKTOP=str(desktop or ''))
    script=r"""
$ErrorActionPreference='Stop'
$s=New-Object -ComObject WScript.Shell
$desktop=$env:ORBIT_LINK_DESKTOP
if ([string]::IsNullOrWhiteSpace($desktop)) { $desktop=$s.SpecialFolders.Item('Desktop') }
if (-not [IO.Directory]::Exists($desktop)) { throw 'Desktop unavailable' }
$p=[IO.Path]::Combine($desktop,'ORBIT.lnk')
$target=$env:ORBIT_LINK_TARGET
$work=[IO.Path]::GetDirectoryName($target)
if (Test-Path -LiteralPath $p) {
    $old=$s.CreateShortcut($p)
    if ($old.TargetPath -ieq $target -and $old.WorkingDirectory -ieq $work -and -not $old.Arguments) { exit 0 }
    throw 'Existing shortcut preserved'
}
$tmp=[IO.Path]::Combine($desktop,('.orbit-'+[guid]::NewGuid().ToString('N')+'.lnk'))
try {
    $link=$s.CreateShortcut($tmp)
    $link.TargetPath=$target
    $link.WorkingDirectory=$work
    $link.Save()
    $saved=$s.CreateShortcut($tmp)
    if ($saved.TargetPath -ine $target -or $saved.WorkingDirectory -ine $work) { throw 'Shortcut verification failed' }
    [IO.File]::Move($tmp,$p)
} finally {
    if ([IO.File]::Exists($tmp)) { [IO.File]::Delete($tmp) }
}
"""
    subprocess.run([str(ps),'-NoLogo','-NoProfile','-NonInteractive','-Command',script],
                   env=env,check=True,timeout=30,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),
                   stdout=subprocess.PIPE,stderr=subprocess.PIPE)
'''

def patch_shortcut(gui):
    source=gui.read_text(encoding='utf-8')
    start=source.index('def create_shortcut(exe):')
    end=source.index('def native_install(',start)
    source=source[:start]+SHORTCUT_FN+'\n\n'+source[end:]
    compile(source,str(gui),'exec')
    gui.write_text(source,encoding='utf-8',newline='\n')
