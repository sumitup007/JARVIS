"""The floating always-on-top JARVIS icon."""

from PyQt6.QtCore import QPoint, QPointF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QMouseEvent, QPainter, QRadialGradient
from PyQt6.QtWidgets import QApplication, QMenu, QWidget

SIZE = 72
MARGIN = 24

STATE_COLORS = {
    "idle": QColor(0, 170, 255),
    "listening": QColor(0, 255, 140),
    "hearing": QColor(190, 255, 60),  # the user is talking (listening = waiting for them)
    "thinking": QColor(255, 190, 0),
    "speaking": QColor(0, 210, 255),
    "error": QColor(255, 70, 70),
}

# Flashed alternately while a reply comes from the local (Ollama) LLM fallback.
LOCAL_LLM_FLASH_COLORS = [QColor(0, 255, 90), QColor(255, 40, 40)]
LOCAL_LLM_FLASH_INTERVAL_TICKS = 9  # ~300ms at the 33ms tick rate


class JarvisOverlay(QWidget):
    activated = pyqtSignal()
    quit_requested = pyqtSignal()
    dashboard_requested = pyqtSignal()

    def __init__(self) -> None:
        super().__init__()
        self._state = "idle"
        self._pulse = 0.0
        self._pulse_dir = 1
        self._flash_tick_count = 0
        self._flash_index = 0
        self._drag_offset: QPoint | None = None
        self._dragged = False

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(SIZE, SIZE)
        self._place_top_right()

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(33)

        self.setToolTip('JARVIS — click to talk, double-clap or "hey jarvis" also works')

    def _place_top_right(self) -> None:
        screen = QApplication.primaryScreen().availableGeometry()
        x = screen.right() - SIZE - MARGIN
        y = screen.top() + MARGIN
        self.move(x, y)

    def set_state(self, state: str) -> None:
        if state == "speaking_local" and self._state != "speaking_local":
            self._flash_tick_count = 0
            self._flash_index = 0
        self._state = state
        self.update()

    def _tick(self) -> None:
        if self._state == "speaking_local":
            self._flash_tick_count += 1
            if self._flash_tick_count >= LOCAL_LLM_FLASH_INTERVAL_TICKS:
                self._flash_tick_count = 0
                self._flash_index = 1 - self._flash_index

        step = 0.04 if self._state == "idle" else 0.09
        self._pulse += step * self._pulse_dir
        if self._pulse >= 1.0:
            self._pulse = 1.0
            self._pulse_dir = -1
        elif self._pulse <= 0.0:
            self._pulse = 0.0
            self._pulse_dir = 1
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802, ANN001
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        if self._state == "speaking_local":
            base_color = LOCAL_LLM_FLASH_COLORS[self._flash_index]
        else:
            base_color = STATE_COLORS.get(self._state, STATE_COLORS["idle"])
        glow = 0.55 + 0.45 * self._pulse
        core_radius = SIZE * 0.24
        outer_radius = SIZE * (0.38 + 0.08 * self._pulse)
        center = QPointF(SIZE / 2, SIZE / 2)

        gradient = QRadialGradient(center, outer_radius)
        glow_color = QColor(base_color)
        glow_color.setAlphaF(0.55 * glow)
        edge_color = QColor(base_color)
        edge_color.setAlphaF(0.0)
        gradient.setColorAt(0.0, glow_color)
        gradient.setColorAt(1.0, edge_color)
        painter.setBrush(gradient)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(center, outer_radius, outer_radius)

        ring_pen_color = QColor(base_color)
        ring_pen_color.setAlphaF(0.9)
        painter.setPen(ring_pen_color)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        ring_radius = SIZE * 0.30
        painter.drawEllipse(center, ring_radius, ring_radius)

        core_color = QColor(base_color)
        core_color.setAlphaF(1.0)
        painter.setBrush(core_color)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(center, core_radius, core_radius)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.pos()
            self._dragged = False
        elif event.button() == Qt.MouseButton.RightButton:
            self._show_context_menu(event.globalPosition().toPoint())

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._drag_offset is not None:
            new_pos = event.globalPosition().toPoint() - self._drag_offset
            if (new_pos - self.pos()).manhattanLength() > 3:
                self._dragged = True
            self.move(new_pos)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            was_dragged = self._dragged
            self._drag_offset = None
            self._dragged = False
            if not was_dragged:
                self.activated.emit()

    def _show_context_menu(self, global_pos: QPoint) -> None:
        menu = QMenu(self)
        dashboard_action = menu.addAction("Dashboard")
        reset_action = menu.addAction("Snap to top-right")
        quit_action = menu.addAction("Quit JARVIS")
        chosen = menu.exec(global_pos)
        if chosen == dashboard_action:
            self.dashboard_requested.emit()
        elif chosen == reset_action:
            self._place_top_right()
        elif chosen == quit_action:
            self.quit_requested.emit()
