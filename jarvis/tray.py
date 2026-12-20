"""System tray presence for JARVIS: a stateful orb icon, a context menu, and
native toast notifications.

Design notes
------------
- JarvisTray is a QObject created on (and living on) the MAIN Qt thread, next
  to the overlay/dashboard. main.py owns it and connects its signals to the
  same code paths the hotkeys/orb menu drive — no duplicated logic.
- The icon is drawn in code with QPainter (a glowing cyan orb, matching
  overlay.py) so there are no asset files to ship; make_orb_icon(state) tints
  it by JARVIS state so the tray reflects idle/listening/thinking/speaking/
  error/sleeping at a glance.
- If the system tray is unavailable (isSystemTrayAvailable() False), every
  method is a safe no-op and the app runs on without a tray — never a crash.
"""

from PyQt6.QtCore import QObject, QPointF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QIcon, QPainter, QPixmap, QRadialGradient
from PyQt6.QtWidgets import QMenu, QSystemTrayIcon

ICON_SIZE = 64

# Same palette as overlay.py's orb, plus a dim "sleeping" tint.
TRAY_STATE_COLORS = {
    "idle": QColor(0, 170, 255),
    "listening": QColor(0, 255, 140),
    "hearing": QColor(190, 255, 60),
    "thinking": QColor(255, 190, 0),
    "speaking": QColor(0, 210, 255),
    "error": QColor(255, 70, 70),
    "sleeping": QColor(120, 120, 170),
}


def make_orb_icon(state: str = "idle") -> QIcon:
    """Draw a glowing orb QIcon tinted by JARVIS state (no asset files)."""
    base = TRAY_STATE_COLORS.get(state, TRAY_STATE_COLORS["idle"])
    pixmap = QPixmap(ICON_SIZE, ICON_SIZE)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    center = QPointF(ICON_SIZE / 2, ICON_SIZE / 2)

    # Soft outer glow.
    outer_radius = ICON_SIZE * 0.46
    gradient = QRadialGradient(center, outer_radius)
    glow_color = QColor(base)
    glow_color.setAlphaF(0.55)
    edge_color = QColor(base)
    edge_color.setAlphaF(0.0)
    gradient.setColorAt(0.0, glow_color)
    gradient.setColorAt(1.0, edge_color)
    painter.setBrush(gradient)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawEllipse(center, outer_radius, outer_radius)

    # Ring.
    ring_color = QColor(base)
    ring_color.setAlphaF(0.9)
    painter.setPen(ring_color)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    ring_radius = ICON_SIZE * 0.32
    painter.drawEllipse(center, ring_radius, ring_radius)

    # Solid core.
    core_color = QColor(base)
    core_color.setAlphaF(1.0)
    painter.setBrush(core_color)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawEllipse(center, ICON_SIZE * 0.22, ICON_SIZE * 0.22)

    painter.end()
    return QIcon(pixmap)


class JarvisTray(QObject):
    """QSystemTrayIcon wrapper with a menu, state-tinted icon, and toasts.

    Signals mirror the tray menu actions; main.py wires them to the same
    handlers as the hotkeys/orb. Double-clicking (or single-clicking) the icon
    starts a talk turn.
    """

    talk_requested = pyqtSignal()
    dashboard_requested = pyqtSignal()
    sleep_toggled = pyqtSignal(bool)
    quit_requested = pyqtSignal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._state = "idle"
        self._activity = ""  # e.g. "downloading qwen3:4b 42%"
        self._tray: QSystemTrayIcon | None = None

        if not QSystemTrayIcon.isSystemTrayAvailable():
            print("[Tray] System tray is unavailable — running without a tray icon.")
            return

        self._tray = QSystemTrayIcon(self)
        self._tray.setIcon(make_orb_icon("idle"))
        self._tray.setToolTip(self._tooltip("idle"))

        menu = QMenu()
        talk_action = menu.addAction("Talk to JARVIS")
        talk_action.triggered.connect(lambda: self.talk_requested.emit())
        dashboard_action = menu.addAction("Open Dashboard")
        dashboard_action.triggered.connect(lambda: self.dashboard_requested.emit())

        self._sleep_action = menu.addAction("Sleep")
        self._sleep_action.setCheckable(True)
        self._sleep_action.toggled.connect(self.sleep_toggled)

        menu.addSeparator()
        quit_action = menu.addAction("Quit JARVIS")
        quit_action.triggered.connect(lambda: self.quit_requested.emit())

        self._menu = menu  # keep a reference alive
        self._tray.setContextMenu(menu)
        self._tray.activated.connect(self._on_activated)
        self._tray.messageClicked.connect(lambda: self.dashboard_requested.emit())
        self._tray.show()

    @property
    def available(self) -> bool:
        return self._tray is not None

    # -- Presence -----------------------------------------------------------

    def _tooltip(self, state: str) -> str:
        text = f"JARVIS — {state}"
        if self._activity:
            text += f" · {self._activity}"
        return text[:127]  # Windows truncates tray tooltips at 127 characters

    def set_activity(self, text: str) -> None:
        """Background activity (e.g. download progress) appended to the tooltip."""
        if text == self._activity:
            return
        self._activity = text
        if self._tray is not None:
            self._tray.setToolTip(self._tooltip(self._state))

    def set_state(self, state: str) -> None:
        """Retint the icon + tooltip to reflect the current JARVIS state."""
        self._state = state
        if self._tray is None:
            return
        self._tray.setIcon(make_orb_icon(state))
        self._tray.setToolTip(self._tooltip(state))

    def set_sleep_checked(self, checked: bool) -> None:
        """Reflect sleep state in the menu without re-emitting sleep_toggled."""
        if self._tray is None:
            return
        self._sleep_action.blockSignals(True)
        self._sleep_action.setChecked(checked)
        self._sleep_action.blockSignals(False)

    def _on_activated(self, reason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.talk_requested.emit()

    # -- Toasts (F3) --------------------------------------------------------

    def notify(self, title: str, message: str, kind: str = "info") -> None:
        """Pop a native tray balloon. kind: reminder|info|error|warning."""
        if self._tray is None:
            return
        icon = {
            "error": QSystemTrayIcon.MessageIcon.Warning,
            "warning": QSystemTrayIcon.MessageIcon.Warning,
        }.get(kind, QSystemTrayIcon.MessageIcon.Information)
        self._tray.showMessage(title, message, icon, 5000)
