"""Experimental window-local blur, opt-in. No desktop capture or global settings.
The undocumented accent policy can be refused or visually ineffective; success
means the request was accepted, not that glass is actually visible.
"""
import ctypes as C
from ctypes import wintypes as W
import os
import sys

STATES = {'acrylic': 4, 'blur': 3, 'clear': 0}
ERRORS = (OSError, RuntimeError, ValueError, TypeError, AttributeError, C.ArgumentError)


class AccentPolicy(C.Structure):
    _fields_ = [('state', C.c_int), ('flags', C.c_int),
                ('color', C.c_uint32), ('animation', C.c_int)]


class CompositionData(C.Structure):
    _fields_ = [('attribute', C.c_int), ('data', C.c_void_p), ('size', C.c_size_t)]


def supported(app):
    try:
        return (os.environ.get('ORBIT_DISABLE_LIQUID_GLASS') != '1' and
                sys.platform == 'win32' and sys.getwindowsversion().build >= 17134
                and app is not None and app.platformName() == 'windows')
    except ERRORS:
        return False


def configure(fn, hwnd, state, tint):
    if state not in (0, 3, 4) or not hwnd:
        return False
    try:
        r,g,b = (int(tint[i:i+2],16) for i in (1,3,5))
        policy = AccentPolicy(state, 0, ((20<<24)|(b<<16)|(g<<8)|r) if state else 0, 0)
        data = CompositionData(19, C.cast(C.pointer(policy), C.c_void_p), C.sizeof(policy))
        return bool(fn(hwnd,C.byref(data)))
    except ERRORS:
        return False


def request(hwnd, state, tint):
    if sys.platform != 'win32':
        return False
    try:
        fn = C.WinDLL('user32',use_last_error=True).SetWindowCompositionAttribute
        fn.argtypes = [W.HWND,C.POINTER(CompositionData)]
        fn.restype = W.BOOL
        return configure(fn,hwnd,state,tint)
    except ERRORS:
        return False


def prepare(window, app, glass):
    """Must run before any winId/show; never mutate window flags at runtime."""
    if not glass.enabled or not supported(app):
        return False
    from PySide6.QtCore import Qt
    flags = window.windowFlags()
    try:
        window.setWindowFlags(flags | Qt.WindowType.FramelessWindowHint)
        window.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground,True)
        window.setAutoFillBackground(False)
        return True
    except ERRORS:
        window.setWindowFlags(flags)
        window.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground,False)
        window.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground,False)
        return False


def apply(window, app, glass, *, prepared, shown):
    if not supported(app):
        return 'unsupported' if glass.enabled else 'disabled'
    if not prepared:
        return 'opaque' if glass.enabled and glass.renderer == 'clear' else ('restart' if glass.enabled else 'disabled')
    if not shown:
        return 'pending' if glass.enabled else 'disabled'
    try:
        hwnd = int(window.winId())
        key=(hwnd,STATES[glass.renderer],glass.tint) if glass.enabled else None
        if key is not None and (getattr(window,'_liquid_request_key',None)==key or request(*key)):
            window._liquid_request_key=key
            return 'opaque' if glass.renderer == 'clear' else 'requested'
        window._liquid_request_key=None
        cleared = request(hwnd,0,glass.tint)
        return 'failed' if glass.enabled or not cleared else 'disabled'
    except ERRORS:
        return 'failed'


# BIS.4: a per-pixel alpha mask, not a binary window region.
ROUND_RADIUS = 28


def mask_geometry(width, height, dpr, radius=ROUND_RADIUS):
    """Physical buffer size and bounded logical radius; no Qt dependency."""
    import math
    if width <= 0 or height <= 0 or dpr <= 0 or not math.isfinite(dpr):
        raise ValueError('Invalid mask dimensions')
    return math.ceil(width*dpr), math.ceil(height*dpr), max(0, min(radius, width/2, height/2))


def alpha_mask(width, height, dpr, radius=ROUND_RADIUS):
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QImage, QPainter, QColor
    pw, ph, r = mask_geometry(width,height,dpr,radius)
    image = QImage(pw,ph,QImage.Format.Format_ARGB32_Premultiplied)
    if image.isNull():
        raise RuntimeError('Alpha mask allocation failed')
    image.setDevicePixelRatio(dpr)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255,255,255,255))
        painter.drawRoundedRect(QRectF(0,0,width,height),r,r)
    finally:
        painter.end()
    return image


def sync_rounding(window, *, enabled):
    """Mask the whole central widget, including the caption and its children.

    This is alpha compositing in the layered Qt window, never setMask/HRGN.
    The mask is rebuilt only for size/DPI changes and disabled when maximized.
    """
    try:
        if not enabled or window.isMaximized() or window.isFullScreen():
            effect = getattr(window,'_smooth_corner_effect',None)
            if effect is not None:
                effect.setEnabled(False)
            return 'cleared'
        from PySide6.QtGui import QBrush, QPixmap
        from PySide6.QtWidgets import QGraphicsOpacityEffect
        root = window.centralWidget()
        if root is None or root.width() <= 0 or root.height() <= 0:
            return 'pending'
        key = (root.width(),root.height(),root.devicePixelRatioF())
        effect = getattr(window,'_smooth_corner_effect',None)
        if effect is None:
            if root.graphicsEffect() is not None:
                return 'failed'
            effect = QGraphicsOpacityEffect(root)
            effect.setOpacity(1.0)
            effect.setEnabled(False)
            root.setGraphicsEffect(effect)
            window._smooth_corner_effect = effect
            window._smooth_corner_key = None
        if getattr(window,'_smooth_corner_key',None) != key:
            image = alpha_mask(*key)
            effect.setOpacityMask(QBrush(QPixmap.fromImage(image)))
            window._smooth_corner_key = key
        effect.setEnabled(True)
        return 'smooth'
    except (ImportError, MemoryError, *ERRORS):
        try:
            effect = getattr(window,'_smooth_corner_effect',None)
            if effect is not None: effect.setEnabled(False)
        except ERRORS:
            pass
        return 'failed'


def native_region(hwnd, width, height, diameter):
    """Clip the system backdrop too. Windows owns HRGN after successful transfer.

    This is only used in the opt-in blur mode; native regions are not antialiased.
    """
    region = None
    try:
        user = C.WinDLL('user32',use_last_error=True)
        setter = user.SetWindowRgn
        setter.argtypes = [W.HWND,W.HRGN,W.BOOL]
        setter.restype = C.c_int
        if diameter <= 0:
            return bool(setter(hwnd,None,True))
        gdi = C.WinDLL('gdi32',use_last_error=True)
        create = gdi.CreateRoundRectRgn
        create.argtypes = [C.c_int]*6
        create.restype = W.HRGN
        delete = gdi.DeleteObject
        delete.argtypes = [W.HGDIOBJ]
        delete.restype = W.BOOL
        region = create(0,0,width,height,diameter,diameter)
        if not region: return False
        if setter(hwnd,region,True):
            region = None  # ownership transferred to Windows
            return True
        return False
    except ERRORS:
        return False
    finally:
        if region:
            try: delete(region)
            except ERRORS: pass


def sync_native_rounding(window, *, enabled):
    """Region follows the window state and physical DPI, not the child widgets."""
    if getattr(window,'_blur_region_busy',False): return True
    window._blur_region_busy=True
    try:
        previous = getattr(window,'_blur_region_key',None)
        if not enabled and previous is None: return True
        hwnd = int(window.winId())
        if previous is not None and previous[0] != hwnd:
            previous = None
            window._blur_region_key = None
        if not enabled or window.isMaximized() or window.isFullScreen():
            if previous is None: return True
            if not native_region(hwnd,0,0,0): return False
            window._blur_region_key = None
            return True
        dpr = window.devicePixelRatioF()
        width,height,radius = mask_geometry(window.width(),window.height(),dpr)
        key = (hwnd,width,height,round(2*radius*dpr))
        if previous == key: return True
        if not native_region(*key): return False
        window._blur_region_key = key
        return True
    except ERRORS:
        return False
    finally:
        window._blur_region_busy=False


def stop_native_blur(window, tint):
    if getattr(window,'_liquid_request_key',None) is not None:
        if not request(int(window.winId()),0,tint): return False
        window._liquid_request_key = None
    return sync_native_rounding(window,enabled=False)


def apply_window_appearance(window, app, glass, *, prepared, shown):
    # Transparent mode keeps the verified antialiased 28 px silhouette. Blur
    # explicitly requests native Acrylic/BlurBehind and clips its backdrop.
    # The system may refuse or render differently; this is not visual proof.
    if prepared and shown and glass.enabled and glass.renderer != 'clear' and supported(app):
        if glass.renderer == 'blur':
            try:
                hwnd=int(window.winId())
                key=getattr(window,'_liquid_request_key',None)
                accepted=key in ((hwnd,4,glass.tint),(hwnd,3,glass.tint))
                if not accepted:
                    for state in (4,3):
                        if request(hwnd,state,glass.tint):
                            window._liquid_request_key=(hwnd,state,glass.tint)
                            accepted=True
                            break
                if accepted and sync_native_rounding(window,enabled=True):
                    if sync_rounding(window,enabled=True) in ('smooth','cleared','pending'):
                        return 'requested'
            except ERRORS:
                pass
        if not stop_native_blur(window,glass.tint):
            sync_rounding(window,enabled=False)
            return 'failed'
        result=sync_rounding(window,enabled=True)
        if result in ('smooth','cleared','pending'):
            return 'smooth_fallback' if glass.renderer=='blur' else 'smooth'
        return 'failed'
    if prepared and shown:
        if not stop_native_blur(window,glass.tint): return 'failed'
        if glass.enabled and glass.renderer == 'clear' and supported(app):
            # The opaque material does not imply a rectangular frame.
            result=sync_rounding(window,enabled=True)
            return 'opaque_rounded' if result in ('smooth','cleared','pending') else 'failed'
        sync_rounding(window,enabled=False)
        return 'disabled' if not glass.enabled else 'failed'
    return apply(window,app,glass,prepared=prepared,shown=shown)


def drag_target(origin, anchor, pointer):
    """Use global logical coordinates; no DWM calls or widget rebuilds on move."""
    return origin + (pointer - anchor)


def start_system_move(window):
    """Use Qt's platform-native system drag, with manual fallback on refusal."""
    try:
        handle = window.windowHandle()
        return handle is not None and bool(handle.startSystemMove())
    except ERRORS:
        return False


def caption_segments(role, maximized=False):
    """Ten logical pixel Windows-style caption glyphs, centred by the painter."""
    if role == 'minimize':
        return ((-5,0,5,0),)
    if role == 'close':
        return ((-5,-5,5,5),(-5,5,5,-5))
    if role == 'maximize':
        if maximized:
            # Back square only where visible; no line through the front square.
            return ((-2,-5,5,-5),(5,-5,5,2),(3,2,5,2),(-2,-5,-2,-3),
                    (-5,-3,3,-3),(3,-3,3,5),(3,5,-5,5),(-5,5,-5,-3))
        return ((-5,-5,5,-5),(5,-5,5,5),(5,5,-5,5),(-5,5,-5,-5))
    raise ValueError('Unknown caption role')


def add_titlebar(window, layout):
    """Both the title label and empty bar initiate native system movement."""
    from PySide6.QtCore import Qt, QEvent, QPointF
    from PySide6.QtGui import QColor, QPainter, QPen, QPalette
    from PySide6.QtWidgets import QWidget,QHBoxLayout,QLabel,QPushButton,QSizeGrip

    class DragBar(QWidget):
        def __init__(self):
            super().__init__()
            self.anchor=None
            self.origin=None
            self.setCursor(Qt.CursorShape.ArrowCursor)

        def eventFilter(self, watched, event):
            if watched is window and event.type()==QEvent.Type.WindowStateChange:
                self.max_button.sync_state()
            return super().eventFilter(watched,event)

        def mousePressEvent(self,event):
            if event.button()==Qt.MouseButton.LeftButton and not window.isMaximized():
                self.anchor=None
                if not start_system_move(window):
                    self.anchor=event.globalPosition().toPoint()
                    self.origin=window.frameGeometry().topLeft()
                event.accept()
            else:
                super().mousePressEvent(event)

        def mouseMoveEvent(self,event):
            if self.anchor is not None and event.buttons() & Qt.MouseButton.LeftButton:
                if not window.isMaximized():
                    window.move(drag_target(self.origin,self.anchor,event.globalPosition().toPoint()))
                event.accept()
            else:
                self.anchor=None
                super().mouseMoveEvent(event)

        def mouseReleaseEvent(self,event):
            self.anchor=None
            super().mouseReleaseEvent(event)

        def mouseDoubleClickEvent(self,event):
            if event.button()==Qt.MouseButton.LeftButton:
                self.anchor=None
                window.showNormal() if window.isMaximized() else window.showMaximized()
                event.accept()
            else:
                super().mouseDoubleClickEvent(event)

    class DragLabel(QLabel):
        # Explicit routing: QLabel may otherwise consume the caption press.
        def mousePressEvent(self,event):
            bar.mousePressEvent(event)
        def mouseMoveEvent(self,event):
            bar.mouseMoveEvent(event)
        def mouseReleaseEvent(self,event):
            bar.mouseReleaseEvent(event)
        def mouseDoubleClickEvent(self,event):
            bar.mouseDoubleClickEvent(event)

    class CaptionButton(QPushButton):
        def __init__(self,role,name,callback):
            super().__init__('',bar)
            self.role=role
            self.setObjectName({'minimize':'LiquidMinimize','maximize':'LiquidMaximize',
                                'close':'LiquidClose'}[role])
            self.setCursor(Qt.CursorShape.ArrowCursor)
            # Keep keyboard access without a persistent focus ring on mouse click.
            self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            self.setAutoDefault(False)
            self.setDefault(False)
            self.setFixedSize(46,32)
            self.setAccessibleName(name); self.setToolTip(name)
            self.clicked.connect(callback)

        def sync_state(self):
            if self.role=='maximize':
                name='Restaurer' if window.isMaximized() else 'Agrandir'
                self.setAccessibleName(name); self.setToolTip(name)
            self.update()

        def paintEvent(self,event):
            super().paintEvent(event)
            painter=QPainter(self)
            try:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing,True)
                color=self.palette().color(QPalette.ColorRole.ButtonText)
                if self.role=='close' and (self.underMouse() or self.isDown()):
                    color=QColor('#ffffff')
                pen=QPen(color)
                pen.setWidthF(1.0); pen.setCapStyle(Qt.PenCapStyle.FlatCap)
                painter.setPen(pen)
                cx,cy=self.width()/2,self.height()/2
                for x1,y1,x2,y2 in caption_segments(self.role,window.isMaximized()):
                    painter.drawLine(QPointF(cx+x1,cy+y1),QPointF(cx+x2,cy+y2))
            finally:
                painter.end()

    def toggle_maximized():
        window.showNormal() if window.isMaximized() else window.showMaximized()
        bar.max_button.sync_state()

    bar=DragBar(); bar.setObjectName('LiquidTitleBar')
    bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground,True)
    line=QHBoxLayout(bar); line.setContentsMargins(10,0,0,0); line.setSpacing(0)
    title=DragLabel('O.R.B.I.T.'); title.setObjectName('LiquidTitleText')
    title.setCursor(Qt.CursorShape.ArrowCursor)
    line.addWidget(title,1)
    line.addWidget(CaptionButton('minimize','Réduire',window.showMinimized))
    bar.max_button=CaptionButton('maximize','Agrandir',toggle_maximized)
    line.addWidget(bar.max_button)
    line.addWidget(CaptionButton('close','Fermer',window.close))
    bar.max_button.sync_state()
    window.installEventFilter(bar)
    layout.addWidget(bar)
    return QSizeGrip(window)
