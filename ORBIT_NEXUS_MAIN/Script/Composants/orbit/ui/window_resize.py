"""Eight resize handles for the custom Qt frame, with bounded manual fallback."""

EDGES = ('left','right','top','bottom','top_left','top_right','bottom_left','bottom_right')


def resized_geometry(rect, delta, edge, minimum, maximum):
    """Resize from a fixed press geometry, preserving the opposite edge."""
    if edge not in EDGES:
        raise ValueError('Unknown resize edge')
    x,y,w,h=rect
    dx,dy=delta
    lo_w,lo_h=minimum
    hi_w,hi_h=maximum
    if 'left' in edge:
        new=max(lo_w,min(hi_w,w-dx)); x+=w-new; w=new
    elif 'right' in edge:
        w=max(lo_w,min(hi_w,w+dx))
    if 'top' in edge:
        new=max(lo_h,min(hi_h,h-dy)); y+=h-new; h=new
    elif 'bottom' in edge:
        h=max(lo_h,min(hi_h,h+dy))
    return x,y,w,h


def handle_rects(width,height,edge=6,corner=32):
    c=min(corner,width//2,height//2)
    e=min(edge,c)
    return dict(left=(0,c,e,height-2*c),right=(width-e,c,e,height-2*c),
                top=(c,0,width-2*c,e),bottom=(c,height-e,width-2*c,e),
                top_left=(0,0,c,c),top_right=(width-c,0,c,c),
                bottom_left=(0,height-c,c,c),bottom_right=(width-c,height-c,c,c))


def start_system_resize(window, edges):
    try:
        handle=window.windowHandle()
        return handle is not None and bool(handle.startSystemResize(edges))
    except (RuntimeError, OSError, AttributeError, TypeError):
        return False


def install_resize_handles(window, root):
    from PySide6.QtCore import Qt, QObject, QEvent, QTimer
    from PySide6.QtGui import QRegion
    from PySide6.QtWidgets import QWidget
    flags={'left':Qt.Edge.LeftEdge,'right':Qt.Edge.RightEdge,
           'top':Qt.Edge.TopEdge,'bottom':Qt.Edge.BottomEdge}
    cursors={'left':Qt.CursorShape.SizeHorCursor,'right':Qt.CursorShape.SizeHorCursor,
             'top':Qt.CursorShape.SizeVerCursor,'bottom':Qt.CursorShape.SizeVerCursor,
             'top_left':Qt.CursorShape.SizeFDiagCursor,'bottom_right':Qt.CursorShape.SizeFDiagCursor,
             'top_right':Qt.CursorShape.SizeBDiagCursor,'bottom_left':Qt.CursorShape.SizeBDiagCursor}

    class Handle(QWidget):
        def __init__(self, edge):
            super().__init__(root)
            self.edge=edge
            parts=edge.split('_')
            self.edges=flags[parts[0]] if len(parts)==1 else flags[parts[0]]|flags[parts[1]]
            self.anchor=None
            self.setObjectName('OrbitResize_'+edge)
            self.setStyleSheet('background: transparent; border: none;')
            self.setCursor(cursors[edge])
            self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        def mousePressEvent(self,event):
            if event.button()==Qt.MouseButton.LeftButton and not (window.isMaximized() or window.isFullScreen()):
                self.anchor=None
                if not start_system_resize(window,self.edges):
                    self.anchor=event.globalPosition().toPoint()
                    g=window.geometry()
                    self.original=(g.x(),g.y(),g.width(),g.height())
                event.accept()
            else: super().mousePressEvent(event)

        def mouseMoveEvent(self,event):
            if self.anchor is not None and event.buttons() & Qt.MouseButton.LeftButton:
                if window.isMaximized() or window.isFullScreen():
                    self.anchor=None; return
                delta=event.globalPosition().toPoint()-self.anchor
                hint=window.minimumSizeHint()
                minimum=(max(window.minimumWidth(),hint.width()),max(window.minimumHeight(),hint.height()))
                maximum=(window.maximumWidth(),window.maximumHeight())
                window.setGeometry(*resized_geometry(self.original,(delta.x(),delta.y()),self.edge,minimum,maximum))
                event.accept()
            else:
                self.anchor=None
                super().mouseMoveEvent(event)

        def mouseReleaseEvent(self,event):
            self.anchor=None
            super().mouseReleaseEvent(event)

    class Manager(QObject):
        def __init__(self):
            super().__init__(root)
            self.handles={e:Handle(e) for e in EDGES}
            root.installEventFilter(self); window.installEventFilter(self)
            self.refresh()

        def refresh(self):
            active=not(window.isMaximized() or window.isFullScreen())
            for name,rect in handle_rects(root.width(),root.height()).items():
                h=self.handles[name]; h.setGeometry(*rect)
                if '_' in name and rect[2] and rect[3]:
                    # Only the L-shaped outer rim intercepts input, never caption buttons.
                    c=rect[2]; e=min(6,c)
                    x=0 if 'left' in name else c-e
                    y=0 if 'top' in name else c-e
                    h.setMask(QRegion(x,0,e,c).united(QRegion(0,y,c,e)))
                h.setVisible(active)
                if active: h.raise_()
                else: h.anchor=None

        def eventFilter(self,watched,event):
            if event.type() in (QEvent.Type.Resize,QEvent.Type.Show,QEvent.Type.WindowStateChange):
                self.refresh()
                if watched is root and event.type()==QEvent.Type.Resize:
                    QTimer.singleShot(0,window._refresh_smooth_corners)
            return False

    return Manager()
