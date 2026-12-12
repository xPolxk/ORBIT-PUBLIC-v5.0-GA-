package main

import (
	"embed"
	"fmt"
	"image/png"
	"runtime"
	"syscall"
	"time"
	"unsafe"
)

//go:embed frames/*.png
var fs embed.FS
var user = syscall.NewLazyDLL("user32.dll")
var gdi = syscall.NewLazyDLL("gdi32.dll")
var kernel = syscall.NewLazyDLL("kernel32.dll")

func u(s string) *syscall.LazyProc { return user.NewProc(s) }
func g(s string) *syscall.LazyProc { return gdi.NewProc(s) }
func k(s string) *syscall.LazyProc { return kernel.NewProc(s) }
func p(v unsafe.Pointer) uintptr   { return uintptr(v) }
func str(s string) uintptr         { return p(unsafe.Pointer(syscall.StringToUTF16Ptr(s))) }

type point struct{ x, y int32 }
type msg struct {
	hwnd   uintptr
	msg    uint32
	wp, lp uintptr
	t      uint32
	pt     point
	priv   uint32
}
type wc struct {
	size, style                                   uint32
	proc                                          uintptr
	ex1, ex2                                      int32
	instance, icon, cursor, bg, menu, name, small uintptr
}
type bi struct {
	size                   uint32
	w, h                   int32
	planes, bits           uint16
	compression, sizeimage uint32
	xp, yp                 int32
	used, important        uint32
	colors                 [1]uint32
}

const W = 320
const N = 192
const Intro = 96
const Loop = 96
const FrameMS = 25
const Duration = 2000
const OrbitMS = 1400

var hwnd, screen, mem, bmp, old, bits uintptr
var start time.Time
var last = -1
var frames [N][]byte
var dest point
var size = point{W, W}
var origin point

func load(i int) []byte {
	if frames[i] != nil {
		return frames[i]
	}
	f, e := fs.Open(fmt.Sprintf("frames/%03d.png", i))
	if e != nil {
		panic(e)
	}
	defer f.Close()
	im, e := png.Decode(f)
	if e != nil {
		panic(e)
	}
	b := make([]byte, W*W*4)
	for y := 0; y < W; y++ {
		for x := 0; x < W; x++ {
			r, gr, bl, a := im.At(x, y).RGBA()
			j := (y*W + x) * 4
			b[j] = byte(bl >> 8)
			b[j+1] = byte(gr >> 8)
			b[j+2] = byte(r >> 8)
			b[j+3] = byte(a >> 8)
		}
	}
	frames[i] = b
	return b
}
func tick() {
	ms := int(time.Since(start) / time.Millisecond)
	if ms >= Duration {
		u("DestroyWindow").Call(hwnd)
		return
	}
	i := ms * Loop / OrbitMS
	if i >= Intro {
		i = Intro + (i-Intro)%Loop
	}
	a := 255
	if ms < 120 {
		a = ms * 255 / 120
	}
	if ms > Duration-320 {
		a = (Duration - ms) * 255 / 320
	}
	if i != last {
		copy(unsafe.Slice((*byte)(unsafe.Pointer(bits)), W*W*4), load(i))
		last = i
	}
	blend := uint32(a)<<16 | 0x01000000
	u("UpdateLayeredWindow").Call(hwnd, screen, p(unsafe.Pointer(&dest)), p(unsafe.Pointer(&size)), mem, p(unsafe.Pointer(&origin)), 0, p(unsafe.Pointer(&blend)), 2)
}
func wnd(h uintptr, m uint32, w, l uintptr) uintptr {
	switch m {
	case 0x113:
		tick()
		return 0
	case 0x100:
		if w == 27 {
			u("DestroyWindow").Call(h)
			return 0
		}
	case 0x202, 0x10:
		u("DestroyWindow").Call(h)
		return 0
	case 2:
		u("KillTimer").Call(h, 1)
		u("PostQuitMessage").Call(0)
		return 0
	}
	r, _, _ := u("DefWindowProcW").Call(h, uintptr(m), w, l)
	return r
}
func main() {
	runtime.LockOSThread()
	u("SetProcessDPIAware").Call()
	inst, _, _ := k("GetModuleHandleW").Call(0)
	cn := str("OrbitSplashLab")
	cursor, _, _ := u("LoadCursorW").Call(0, 32512)
	c := wc{size: uint32(unsafe.Sizeof(wc{})), proc: syscall.NewCallback(wnd), instance: inst, cursor: cursor, name: cn}
	r, _, _ := u("RegisterClassExW").Call(p(unsafe.Pointer(&c)))
	if r == 0 {
		return
	}
	sw, _, _ := u("GetSystemMetrics").Call(0)
	sh, _, _ := u("GetSystemMetrics").Call(1)
	dest = point{(int32(sw) - W) / 2, (int32(sh) - W) / 2}
	hwnd, _, _ = u("CreateWindowExW").Call(0x80000|0x80|0x8, cn, str("ORBIT — Splash UI Lab"), 0x80000000, uintptr(dest.x), uintptr(dest.y), W, W, 0, 0, inst, 0)
	if hwnd == 0 {
		return
	}
	screen, _, _ = u("GetDC").Call(0)
	mem, _, _ = g("CreateCompatibleDC").Call(screen)
	b := bi{size: 40, w: W, h: -W, planes: 1, bits: 32}
	bmp, _, _ = g("CreateDIBSection").Call(mem, p(unsafe.Pointer(&b)), 0, p(unsafe.Pointer(&bits)), 0, 0)
	if bmp == 0 || bits == 0 {
		return
	}
	old, _, _ = g("SelectObject").Call(mem, bmp)
	defer func() {
		g("SelectObject").Call(mem, old)
		g("DeleteObject").Call(bmp)
		g("DeleteDC").Call(mem)
		u("ReleaseDC").Call(0, screen)
	}()
	start = time.Now()
	tick()
	u("ShowWindow").Call(hwnd, 5)
	u("SetTimer").Call(hwnd, 1, FrameMS, 0)
	var m msg
	for {
		r, _, _ := u("GetMessageW").Call(p(unsafe.Pointer(&m)), 0, 0, 0)
		if int32(r) <= 0 {
			break
		}
		u("TranslateMessage").Call(p(unsafe.Pointer(&m)))
		u("DispatchMessageW").Call(p(unsafe.Pointer(&m)))
	}
}
