package main

import (
	"bufio"
	"embed"
	"encoding/json"
	"fmt"
	"image/png"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"syscall"
	"time"
	"unsafe"
)

//go:embed assets/*.png
var assets embed.FS
var user = syscall.NewLazyDLL("user32.dll")
var gdi = syscall.NewLazyDLL("gdi32.dll")
var kernel = syscall.NewLazyDLL("kernel32.dll")
var ole = syscall.NewLazyDLL("ole32.dll")

func u(n string) *syscall.LazyProc  { return user.NewProc(n) }
func g(n string) *syscall.LazyProc  { return gdi.NewProc(n) }
func k(n string) *syscall.LazyProc  { return kernel.NewProc(n) }
func o(n string) *syscall.LazyProc  { return ole.NewProc(n) }
func ptr(v unsafe.Pointer) uintptr  { return uintptr(v) }
func str(v string) uintptr          { return ptr(unsafe.Pointer(syscall.StringToUTF16Ptr(v))) }
func color(r, g, b uintptr) uintptr { return r | g<<8 | b<<16 }

const W = 768
const H = 700
const WM_DESTROY = 2
const WM_PAINT = 15
const WM_CLOSE = 16
const WM_ERASEBKGND = 20
const WM_NCHITTEST = 0x84
const WM_TIMER = 0x113
const WM_LBUTTONUP = 0x202
const WM_CTLCOLOREDIT = 0x133
const WM_KEYDOWN = 0x100
const WM_SYSKEYDOWN = 0x104
const WM_SETCURSOR = 0x20
const WS_POPUP = 0x80000000
const WS_SYSMENU = 0x80000
const WS_MINIMIZEBOX = 0x20000
const WS_CHILD = 0x40000000
const WS_VISIBLE = 0x10000000

var hwnd, edit, font, brush uintptr
var stage, progress int
var shortcut = false
var launch = true
var cw, ch int32 = W, H
var bitmap []byte
var bw, bh int32
var loaded string
var arrow, hand uintptr
var isClosing bool
var running, finished, failed bool
var source, destination, statusText string
var started time.Time
var elapsedText string
var events = make(chan backendEvent, 64)

type backendEvent struct {
	Kind    string `json:"kind"`
	Label   string `json:"label"`
	N       int    `json:"n"`
	Total   int    `json:"total"`
	Warning string `json:"warning"`
	Dest    string `json:"dest"`
}

func alert(message string) {
	u("MessageBoxW").Call(hwnd, str(message), str("O.R.B.I.T. — Setup"), 0x30)
}
func pathText() string {
	var b [32768]uint16
	u("GetWindowTextW").Call(edit, ptr(unsafe.Pointer(&b[0])), uintptr(len(b)))
	return syscall.UTF16ToString(b[:])
}
func fileOK(p string) bool { info, e := os.Stat(p); return e == nil && info.Mode().IsRegular() }
func pythonCommand() (string, []string, error) {
	p := filepath.Join(source, "Script", "Python", "python.exe")
	if fileOK(p) {
		return p, nil, nil
	}
	for _, p = range []string{filepath.Join(os.Getenv("WINDIR"), "py.exe"), filepath.Join(os.Getenv("LOCALAPPDATA"), "Programs", "Python", "Launcher", "py.exe")} {
		if filepath.IsAbs(p) && fileOK(p) {
			return p, []string{"-3"}, nil
		}
	}
	for _, name := range []string{"py.exe", "python.exe"} {
		p, e := exec.LookPath(name)
		if e == nil && filepath.IsAbs(p) {
			if name == "py.exe" {
				return p, []string{"-3"}, nil
			}
			return p, nil, nil
		}
	}
	return "", nil, fmt.Errorf("Python 3.11+ est requis pour ce paquet de qualification.")
}
func beginInstall() {
	if running || finished {
		return
	}
	destination = strings.TrimSpace(pathText())
	if !filepath.IsAbs(destination) {
		alert("Indiquez un dossier de destination absolu.")
		return
	}
	py, args, e := pythonCommand()
	if e != nil {
		alert(e.Error())
		return
	}
	backend := filepath.Join(source, "Script", "Composants", "scripts", "public_release", "setup_gui.py")
	if !fileOK(backend) {
		alert("Composants introuvables. Conservez le dossier Script.")
		return
	}
	args = append(args, "-I", "-u", backend, "--native-install", destination)
	if shortcut {
		args = append(args, "--shortcut")
	}
	cmd := exec.Command(py, args...)
	cmd.Dir = source
	cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: 0x08000000}
	pipe, e := cmd.StdoutPipe()
	if e != nil {
		alert(e.Error())
		return
	}
	if e = cmd.Start(); e != nil {
		alert(e.Error())
		return
	}
	running = true
	failed = false
	started = time.Now()
	statusText = "Vérification de la distribution"
	switchStage(1)
	go func() {
		scanner := bufio.NewScanner(pipe)
		scanner.Buffer(make([]byte, 4096), 256*1024)
		var success *backendEvent
		var detail string
		for scanner.Scan() {
			var v backendEvent
			if json.Unmarshal(scanner.Bytes(), &v) != nil {
				continue
			}
			switch v.Kind {
			case "copy", "backend":
				events <- v
			case "success":
				success = &v
			case "error":
				detail = v.Label
			}
		}
		err := cmd.Wait()
		if err == nil && success != nil && fileOK(filepath.Join(success.Dest, "ORBIT.exe")) {
			events <- *success
			return
		}
		if detail == "" {
			detail = "La préparation n’a pas abouti. Consultez les rapports SETUP locaux."
		}
		events <- backendEvent{Kind: "error", Label: detail}
	}()
}
func pollInstall() {
	for {
		select {
		case v := <-events:
			switch v.Kind {
			case "copy":
				if v.Total > 0 {
					p := 5 + 17*v.N/v.Total
					if p > progress {
						progress = p
					}
				}
				statusText = v.Label
			case "backend":
				p := 25 + 70*v.N/7
				if p > progress {
					progress = p
				}
				statusText = v.Label
			case "success":
				running = false
				finished = true
				destination = v.Dest
				progress = 100
				switchStage(2)
				if v.Warning != "" {
					alert(v.Warning)
				}
				return
			case "error":
				running = false
				failed = true
				statusText = "Préparation interrompue"
				repaint()
				alert(v.Label)
				return
			}
		default:
			sec := int(time.Since(started).Seconds())
			elapsedText = fmt.Sprintf("%02d:%02d écoulées", sec/60, sec%60)
			repaint()
			return
		}
	}
}
func complete() {
	if !finished {
		return
	}
	if launch {
		exe := filepath.Join(destination, "ORBIT.exe")
		cmd := exec.Command(exe)
		cmd.Dir = destination
		if e := cmd.Start(); e != nil {
			alert(e.Error())
			return
		}
		cmd.Process.Release()
	}
	u("PostMessageW").Call(hwnd, WM_CLOSE, 0, 0)
}

type point struct{ x, y int32 }
type rect struct{ l, t, r, b int32 }
type message struct {
	hwnd   uintptr
	msg    uint32
	wp, lp uintptr
	t      uint32
	pt     point
	priv   uint32
}
type paint struct {
	dc              uintptr
	erase           int32
	r               rect
	restore, update int32
	reserved        [32]byte
}
type wndclass struct {
	size, style                                   uint32
	proc                                          uintptr
	extra1, extra2                                int32
	instance, icon, cursor, bg, menu, name, small uintptr
}
type bitmapinfo struct {
	size                   uint32
	w, h                   int32
	planes, bits           uint16
	compression, sizeimage uint32
	xp, yp                 int32
	used, important        uint32
	colors                 [1]uint32
}
type guid struct {
	a    uint32
	b, c uint16
	d    [8]byte
}

func sx(x int) int                     { return int(int64(x) * int64(cw) / W) }
func sy(y int) int                     { return int(int64(y) * int64(ch) / H) }
func coords(lp uintptr) (int, int)     { return int(int16(lp & 0xffff)), int(int16(lp >> 16 & 0xffff)) }
func logical(x, y int) (int, int)      { return x * W / int(cw), y * H / int(ch) }
func inside(x, y, l, t, r, b int) bool { return x >= l && x < r && y >= t && y < b }
func checked(b bool) int {
	if b {
		return 1
	}
	return 0
}
func frame() string {
	if stage == 1 {
		return fmt.Sprintf("assets/p%03d.png", min(100, max(0, progress/5*5)))
	}
	if stage == 2 {
		return fmt.Sprintf("assets/s2_%d.png", checked(launch))
	}
	return fmt.Sprintf("assets/s0_%d.png", checked(shortcut))
}
func loadFrame() {
	name := frame()
	if name == loaded {
		return
	}
	f, e := assets.Open(name)
	if e != nil {
		return
	}
	defer f.Close()
	im, e := png.Decode(f)
	if e != nil {
		return
	}
	b := im.Bounds()
	bw, bh = int32(b.Dx()), int32(b.Dy())
	bitmap = make([]byte, int(bw*bh)*4)
	for y := 0; y < int(bh); y++ {
		for x := 0; x < int(bw); x++ {
			r, g, b, _ := im.At(x, y).RGBA()
			i := (y*int(bw) + x) * 4
			bitmap[i] = byte(b >> 8)
			bitmap[i+1] = byte(g >> 8)
			bitmap[i+2] = byte(r >> 8)
			bitmap[i+3] = 255
		}
	}
	loaded = name
}
func repaint() { u("InvalidateRect").Call(hwnd, 0, 0) }
func switchStage(s int) {
	u("KillTimer").Call(hwnd, 1)
	stage = s
	if s == 1 {
		progress = 0
		u("SetTimer").Call(hwnd, 1, 150, 0)
	}
	if s == 0 {
		u("ShowWindow").Call(edit, 5)
	} else {
		u("ShowWindow").Call(edit, 0)
		u("SetFocus").Call(hwnd)
	}
	repaint()
}
func perform() {
	switch stage {
	case 0:
		beginInstall()
	case 1:
		if failed {
			u("PostMessageW").Call(hwnd, WM_CLOSE, 0, 0)
		}
	case 2:
		complete()
	}
}
func click(x, y int) {
	if inside(x, y, 710, 10, 734, 51) {
		u("ShowWindow").Call(hwnd, 6)
		return
	}
	if inside(x, y, 734, 10, 765, 51) {
		u("PostMessageW").Call(hwnd, WM_CLOSE, 0, 0)
		return
	}
	if stage == 0 {
		if inside(x, y, 616, 489, 739, 530) {
			browse()
			return
		}
		if inside(x, y, 29, 541, 390, 569) {
			shortcut = !shortcut
			repaint()
			return
		}
		if inside(x, y, 669, 630, 751, 666) {
			perform()
			return
		}
	}
	if stage == 2 {
		if inside(x, y, 29, 522, 225, 554) {
			launch = !launch
			repaint()
			return
		}
		if inside(x, y, 659, 630, 751, 666) {
			perform()
			return
		}
	}
}
func hot(x, y int) bool {
	if inside(x, y, 710, 10, 765, 51) {
		return true
	}
	if stage == 0 {
		return inside(x, y, 616, 489, 739, 530) || inside(x, y, 29, 541, 390, 569) || inside(x, y, 669, 630, 751, 666)
	}
	if stage == 1 {
		return false
	}
	return inside(x, y, 29, 522, 225, 554) || inside(x, y, 659, 630, 751, 666)
}
func comcall(obj uintptr, index int, args ...uintptr) uintptr {
	vt := *(*uintptr)(unsafe.Pointer(obj))
	fn := *(*uintptr)(unsafe.Pointer(vt + uintptr(index)*unsafe.Sizeof(uintptr(0))))
	a := append([]uintptr{obj}, args...)
	r, _, _ := syscall.SyscallN(fn, a...)
	return r
}
func ok(hr uintptr) bool { return int32(hr) >= 0 }
func widePath(p uintptr) string {
	var b []uint16
	for i := 0; i < 32768; i++ {
		c := *(*uint16)(unsafe.Pointer(p + uintptr(i*2)))
		if c == 0 {
			break
		}
		b = append(b, c)
	}
	return syscall.UTF16ToString(b)
}
func browse() {
	cls := guid{0xdc1c5a9c, 0xe88a, 0x4dde, [8]byte{0xa5, 0xa1, 0x60, 0xf8, 0x2a, 0x20, 0xae, 0xf7}}
	iid := guid{0xd57c7288, 0xd4ad, 0x4768, [8]byte{0xbe, 0x02, 0x9d, 0x96, 0x95, 0x32, 0xd9, 0x60}}
	var dialog uintptr
	hr, _, _ := o("CoCreateInstance").Call(ptr(unsafe.Pointer(&cls)), 0, 1, ptr(unsafe.Pointer(&iid)), ptr(unsafe.Pointer(&dialog)))
	if !ok(hr) || dialog == 0 {
		return
	}
	defer comcall(dialog, 2)
	var opts uint32
	comcall(dialog, 10, ptr(unsafe.Pointer(&opts)))
	comcall(dialog, 9, uintptr(opts|0x20|0x40|0x800))
	comcall(dialog, 17, str("Choisir le dossier de destination"))
	if !ok(comcall(dialog, 3, hwnd)) {
		return
	}
	var item uintptr
	if !ok(comcall(dialog, 20, ptr(unsafe.Pointer(&item)))) || item == 0 {
		return
	}
	defer comcall(item, 2)
	var path uintptr
	if !ok(comcall(item, 5, 0x80058000, ptr(unsafe.Pointer(&path)))) || path == 0 {
		return
	}
	defer o("CoTaskMemFree").Call(path)
	u("SetWindowTextW").Call(edit, str(filepath.Join(widePath(path), "ORBIT")))
}
func wnd(h uintptr, m uint32, w, l uintptr) uintptr {
	switch m {
	case WM_ERASEBKGND:
		return 1
	case WM_PAINT:
		var ps paint
		dc, _, _ := u("BeginPaint").Call(h, ptr(unsafe.Pointer(&ps)))
		loadFrame()
		if len(bitmap) > 0 {
			bi := bitmapinfo{size: 40, w: bw, h: -bh, planes: 1, bits: 32}
			g("SetStretchBltMode").Call(dc, 4)
			g("StretchDIBits").Call(dc, 0, 0, uintptr(cw), uintptr(ch), 0, 0, uintptr(bw), uintptr(bh), ptr(unsafe.Pointer(&bitmap[0])), ptr(unsafe.Pointer(&bi)), 0, 0x00cc0020)
		}
		if stage == 1 { // Real event text and elapsed time, replacing the decorative status line.
			rb := rect{int32(sx(28)), int32(sy(453)), int32(sx(741)), int32(sy(478))}
			u("FillRect").Call(dc, ptr(unsafe.Pointer(&rb)), brush)
			g("SetBkMode").Call(dc, 1)
			g("SetTextColor").Call(dc, color(243, 243, 246))
			old, _, _ := g("SelectObject").Call(dc, font)
			label := []rune(statusText)
			if len(label) > 58 {
				label = label[:58]
			}
			t := string(label)
			g("TextOutW").Call(dc, uintptr(sx(29)), uintptr(sy(458)), str(t), uintptr(len(syscall.StringToUTF16(t))-1))
			t = fmt.Sprintf("%d %%", progress)
			g("TextOutW").Call(dc, uintptr(sx(675)), uintptr(sy(458)), str(t), uintptr(len(t)))
			g("SetTextColor").Call(dc, color(180, 177, 189))
			t = elapsedText
			g("TextOutW").Call(dc, uintptr(sx(29)), uintptr(sy(600)), str(t), uintptr(len(syscall.StringToUTF16(t))-1))
			g("SelectObject").Call(dc, old)
		}
		u("EndPaint").Call(h, ptr(unsafe.Pointer(&ps)))
		return 0
	case WM_NCHITTEST:
		x, y := coords(l)
		p := point{int32(x), int32(y)}
		u("ScreenToClient").Call(h, ptr(unsafe.Pointer(&p)))
		x, y = logical(int(p.x), int(p.y))
		if y >= 0 && y < 63 && x >= 0 && x < 707 {
			return 2
		}
		return 1
	case WM_SETCURSOR:
		var p point
		u("GetCursorPos").Call(ptr(unsafe.Pointer(&p)))
		u("ScreenToClient").Call(h, ptr(unsafe.Pointer(&p)))
		x, y := logical(int(p.x), int(p.y))
		if hot(x, y) {
			u("SetCursor").Call(hand)
			return 1
		}
		u("SetCursor").Call(arrow)
		return 1
	case WM_LBUTTONUP:
		x, y := coords(l)
		x, y = logical(x, y)
		click(x, y)
		return 0
	case WM_CTLCOLOREDIT:
		g("SetTextColor").Call(w, color(243, 243, 246))
		g("SetBkColor").Call(w, color(17, 17, 22))
		return brush
	case WM_TIMER:
		if w == 1 && stage == 1 && running {
			pollInstall()
		}
		return 0
	case WM_CLOSE:
		if running {
			return 0
		}
		if !isClosing {
			isClosing = true
			u("DestroyWindow").Call(h)
		}
		return 0
	case WM_DESTROY:
		u("KillTimer").Call(h, 1)
		u("PostQuitMessage").Call(0)
		return 0
	}
	r, _, _ := u("DefWindowProcW").Call(h, uintptr(m), w, l)
	return r
}
func main() {
	runtime.LockOSThread()
	exe, e := os.Executable()
	if e != nil {
		os.Exit(1)
	}
	source = filepath.Dir(exe)
	selftest := len(os.Args) == 2 && os.Args[1] == "--selftest-ui"
	if selftest {
		for _, st := range []int{0, 1, 2} {
			stage = st
			progress = 65
			loadFrame()
			if len(bitmap) == 0 || loaded != frame() {
				os.Exit(2)
			}
		}
		stage = 0
		progress = 0
	}

	o("CoInitializeEx").Call(0, 2)
	defer o("CoUninitialize").Call()
	u("SetProcessDPIAware").Call()
	dpi := uintptr(96)
	if p := u("GetDpiForSystem"); p.Find() == nil {
		if d, _, _ := p.Call(); d > 0 {
			dpi = d
		}
	}
	var work rect
	u("SystemParametersInfoW").Call(0x30, 0, ptr(unsafe.Pointer(&work)), 0)
	ww, wh := work.r-work.l, work.b-work.t
	if ww <= 0 || wh <= 0 {
		ww, wh = 1280, 800
	}
	scale := float64(dpi) / 96
	if s := float64(ww-24) / W; s < scale {
		scale = s
	}
	if s := float64(wh-24) / H; s < scale {
		scale = s
	}
	cw, ch = int32(W*scale), int32(H*scale)
	instance, _, _ := k("GetModuleHandleW").Call(0)
	arrow, _, _ = u("LoadCursorW").Call(0, 32512)
	hand, _, _ = u("LoadCursorW").Call(0, 32649)
	icon, _, _ := u("LoadIconW").Call(0, 32512)
	name := syscall.StringToUTF16Ptr("ORBIT_SETUP_PUBLIC")
	wc := wndclass{style: 3, proc: syscall.NewCallback(wnd), instance: instance, icon: icon, cursor: arrow, name: ptr(unsafe.Pointer(name)), small: icon}
	wc.size = uint32(unsafe.Sizeof(wc))
	a, _, _ := u("RegisterClassExW").Call(ptr(unsafe.Pointer(&wc)))
	if a == 0 {
		os.Exit(3)
	}
	hwnd, _, _ = u("CreateWindowExW").Call(0, ptr(unsafe.Pointer(name)), str("O.R.B.I.T. — Setup"), WS_POPUP|WS_SYSMENU|WS_MINIMIZEBOX, uintptr(work.l+(ww-cw)/2), uintptr(work.t+(wh-ch)/2), uintptr(cw), uintptr(ch), 0, 0, instance, 0)
	if hwnd == 0 {
		os.Exit(4)
	}
	rgn, _, _ := g("CreateRoundRectRgn").Call(0, 0, uintptr(cw+1), uintptr(ch+1), uintptr(sx(34)), uintptr(sy(34)))
	if rgn != 0 {
		r, _, _ := u("SetWindowRgn").Call(hwnd, rgn, 1)
		if r == 0 {
			g("DeleteObject").Call(rgn)
		}
	}
	brush, _, _ = g("CreateSolidBrush").Call(color(17, 17, 22))
	defer g("DeleteObject").Call(brush)
	edit, _, _ = u("CreateWindowExW").Call(0, str("EDIT"), str(source), WS_CHILD|WS_VISIBLE|0x80|0x10000, uintptr(sx(46)), uintptr(sy(498)), uintptr(sx(558)), uintptr(sy(26)), hwnd, 101, instance, 0)
	font, _, _ = g("CreateFontW").Call(uintptr(int64(-sy(16))), 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 5, 0, str("Segoe UI"))
	defer g("DeleteObject").Call(font)
	u("SendMessageW").Call(edit, 0x30, font, 1)
	u("SendMessageW").Call(edit, 0xd3, 1, 0)
	u("SendMessageW").Call(edit, 0xc5, 1024, 0)
	u("ShowWindow").Call(hwnd, 5)
	u("UpdateWindow").Call(hwnd)
	u("SetFocus").Call(hwnd)
	if selftest {
		for _, st := range []int{0, 1, 2} {
			stage = st
			progress = 65
			repaint()
			u("UpdateWindow").Call(hwnd)
			if loaded != frame() {
				os.Exit(5)
			}
		}
		u("DestroyWindow").Call(hwnd)
		return
	}
	var msg message
	for {
		v, _, _ := u("GetMessageW").Call(ptr(unsafe.Pointer(&msg)), 0, 0, 0)
		if int32(v) <= 0 {
			break
		}
		if msg.msg == WM_KEYDOWN {
			switch msg.wp {
			case 27:
				u("PostMessageW").Call(hwnd, WM_CLOSE, 0, 0)
				continue
			case 13:
				perform()
				continue
			case 9:
				if stage == 0 {
					if msg.hwnd == edit {
						u("SetFocus").Call(hwnd)
					} else {
						u("SetFocus").Call(edit)
					}
				}
				continue
			case 32:
				if msg.hwnd == hwnd {
					if stage == 0 {
						shortcut = !shortcut
						repaint()
					} else if stage == 2 {
						launch = !launch
						repaint()
					}
					continue
				}
			}
		}
		u("TranslateMessage").Call(ptr(unsafe.Pointer(&msg)))
		u("DispatchMessageW").Call(ptr(unsafe.Pointer(&msg)))
	}
}
