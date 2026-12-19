"""Click-through screen ink for the screen agent.

Draws on top of everything without taking clicks or focus: a banner while
JARVIS controls the screen, a ripple where it clicks, and guide mode's
pointers, circles, arrows and highlights. Clicks, Windows' hit-testing and
UI Automation all pass straight through it to the app underneath.

The vision model must not see the ink. Windows can't exclude a per-pixel
translucent window from capture (SetWindowDisplayAffinity fails for them on
Windows 10), so the agent calls hide_for_capture() / restore_after_capture()
around each screenshot instead.

Shapes arrive in physical screen pixels from the agent's thread via the
draw_requested signal (queued onto the Qt main thread).
"""

import ctypes
import math
import threading
import time

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QFont, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QApplication, QWidget

RIPPLE_SEC = 0.6
GUIDE_SHAPE_SEC = 120.0  # guide marks stay until cleared or the next step
WDA_EXCLUDEFROMCAPTURE = 0x11

ACCENT = QColor(0, 200, 255)
GUIDE = QColor(255, 196, 0)


class InkOverlay(QWidget):
    draw_requested = pyqtSignal(list)
    banner_requested = pyqtSignal(str)
    _capture_hide = pyqtSignal(object)  # threading.Event, set once hidden
    _capture_show = pyqtSignal()

    def __init__(self) -> None:
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._shapes: list[tuple[dict, float, float]] = []  # (shape, born, expires)
        self._banner = ""
        self._excluded = False
        self._exclusion_tried = False
        self._showing = False             # read from the agent thread; a bool is atomic
        self._hidden_for_capture = False
        self.draw_requested.connect(self._on_draw)
        self.banner_requested.connect(self._on_banner)
        self._capture_hide.connect(self._on_capture_hide)
        self._capture_show.connect(self._on_capture_show)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)

    # -- any thread except the GUI thread ----------------------------------------

    def hide_for_capture(self, timeout: float = 0.5) -> None:
        """Get the ink off the screen before a screenshot; returns once it's gone."""
        if self._excluded or not self._showing:
            return
        done = threading.Event()
        self._capture_hide.emit(done)
        done.wait(timeout)

    def restore_after_capture(self) -> None:
        if self._hidden_for_capture:
            self._capture_show.emit()

    # -- slots (main thread) ---------------------------------------------------

    def _on_capture_hide(self, done) -> None:
        if self.isVisible():
            self._hidden_for_capture = True
            self.hide()
            QTimer.singleShot(80, done.set)  # a couple of frames for the desktop to redraw
        else:
            done.set()

    def _on_capture_show(self) -> None:
        if self._hidden_for_capture:
            self._hidden_for_capture = False
            self._refresh()

    def _on_draw(self, shapes: list) -> None:
        now = time.monotonic()
        for shape in shapes:
            if shape.get("type") == "clear":
                self._shapes.clear()
                continue
            life = RIPPLE_SEC if shape.get("type") == "ripple" else GUIDE_SHAPE_SEC
            self._shapes.append((shape, now, now + life))
        self._refresh()

    def _on_banner(self, text: str) -> None:
        self._banner = text
        self._refresh()

    def _refresh(self) -> None:
        if self._shapes or self._banner:
            if self._hidden_for_capture:
                self.update()  # stays hidden until the screenshot is done
                return
            if not self.isVisible():
                screen = QApplication.primaryScreen()
                self.setGeometry(screen.geometry())
                self.show()
                self._exclude_from_capture()
            self._showing = True
            if not self._timer.isActive():
                self._timer.start(33)
        else:
            self._showing = False
            self._timer.stop()
            self.hide()
        self.update()

    def _exclude_from_capture(self) -> None:
        """Works where Windows supports it for translucent windows (not on
        Windows 10); otherwise hide_for_capture() does the job."""
        if self._exclusion_tried:
            return
        self._exclusion_tried = True
        try:
            self._excluded = bool(ctypes.windll.user32.SetWindowDisplayAffinity(
                int(self.winId()), WDA_EXCLUDEFROMCAPTURE))
        except Exception:  # noqa: BLE001
            self._excluded = False

    def _tick(self) -> None:
        now = time.monotonic()
        before = len(self._shapes)
        self._shapes = [s for s in self._shapes if s[2] > now]
        if not self._shapes and not self._banner:
            self._refresh()
        elif before != len(self._shapes) or any(s[0].get("type") in ("ripple", "point") for s in self._shapes):
            self.update()

    # -- painting -------------------------------------------------------------------

    def _p(self, x: float, y: float) -> QPointF:
        """Physical screen pixels -> this widget's logical coordinates."""
        screen = QApplication.primaryScreen()
        dpr = screen.devicePixelRatio() or 1.0
        geo = screen.geometry()
        return QPointF(x / dpr - geo.x(), y / dpr - geo.y())

    def _len(self, value: float) -> float:
        return value / (QApplication.primaryScreen().devicePixelRatio() or 1.0)

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        now = time.monotonic()
        for shape, born, _ in self._shapes:
            kind = shape.get("type")
            if kind == "ripple":
                self._ripple(painter, shape, (now - born) / RIPPLE_SEC)
            elif kind == "point":
                self._pointer(painter, shape, now - born)
            elif kind == "circle":
                painter.setPen(QPen(GUIDE, 4))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                r = self._len(shape["r"])
                painter.drawEllipse(self._p(shape["x"], shape["y"]), r, r)
            elif kind == "arrow":
                self._arrow(painter, self._p(shape["x1"], shape["y1"]), self._p(shape["x2"], shape["y2"]))
            elif kind == "highlight":
                top_left = self._p(shape["x"], shape["y"])
                rect = QRectF(top_left.x(), top_left.y(), self._len(shape["w"]), self._len(shape["h"]))
                painter.setPen(QPen(GUIDE, 3))
                painter.setBrush(QColor(255, 196, 0, 50))
                painter.drawRoundedRect(rect, 6, 6)
        if self._banner:
            self._draw_banner(painter)
        painter.end()

    def _ripple(self, painter: QPainter, shape: dict, t: float) -> None:
        t = min(max(t, 0.0), 1.0)
        color = QColor(ACCENT)
        color.setAlphaF(1.0 - t)
        painter.setPen(QPen(color, 3))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(self._p(shape["x"], shape["y"]), 6 + 22 * t, 6 + 22 * t)

    def _pointer(self, painter: QPainter, shape: dict, age: float) -> None:
        tip = self._p(shape["x"], shape["y"])
        pulse = 14 + 6 * math.sin(age * 5)
        painter.setPen(QPen(GUIDE, 3))
        painter.setBrush(QColor(255, 196, 0, 60))
        painter.drawEllipse(tip, pulse, pulse)
        self._arrow(painter, QPointF(tip.x() + 70, tip.y() + 70), QPointF(tip.x() + 12, tip.y() + 12))
        label = shape.get("label") or ""
        if label:
            font = QFont("Segoe UI", 11, QFont.Weight.DemiBold)
            painter.setFont(font)
            width = painter.fontMetrics().horizontalAdvance(label) + 20
            box = QRectF(tip.x() + 64, tip.y() + 72, width, 28)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(20, 24, 32, 230))
            painter.drawRoundedRect(box, 8, 8)
            painter.setPen(QColor(255, 255, 255))
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, label)

    @staticmethod
    def _arrow(painter: QPainter, start: QPointF, end: QPointF) -> None:
        painter.setPen(QPen(GUIDE, 4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawLine(start, end)
        angle = math.atan2(end.y() - start.y(), end.x() - start.x())
        head = QPainterPath(end)
        for side in (-1, 1):
            a = angle + math.pi + side * 0.45
            head.lineTo(QPointF(end.x() + 16 * math.cos(a), end.y() + 16 * math.sin(a)))
            head.moveTo(end)
        painter.drawPath(head)

    def _draw_banner(self, painter: QPainter) -> None:
        font = QFont("Segoe UI", 10, QFont.Weight.DemiBold)
        painter.setFont(font)
        width = painter.fontMetrics().horizontalAdvance(self._banner) + 36
        box = QRectF((self.width() - width) / 2, 10, width, 30)
        painter.setPen(QPen(ACCENT, 1.5))
        painter.setBrush(QBrush(QColor(10, 18, 30, 225)))
        painter.drawRoundedRect(box, 15, 15)
        painter.setPen(QColor(220, 240, 255))
        painter.drawText(box, Qt.AlignmentFlag.AlignCenter, self._banner)
