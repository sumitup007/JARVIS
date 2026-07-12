"""Global hotkeys via the Win32 RegisterHotKey API.

Ctrl+Alt+J starts a voice turn (same as clicking the orb) and Ctrl+Alt+D
shows/raises the dashboard — from anywhere in Windows, no focus needed.

How it works: RegisterHotKey (called with hWnd=None on the MAIN thread, so
the WM_HOTKEY messages land in the GUI thread's message queue) plus a
QAbstractNativeEventFilter installed on the QApplication that spots those
WM_HOTKEY messages and re-emits them as Qt signals. Registration failures
(another app already owns the combo) print a warning and are otherwise
ignored — JARVIS keeps running without that hotkey.

PyQt6 can't multiply-inherit from two Qt classes, so the filter holds a tiny
QObject for the signals and re-exposes its bound signals as `hotkey_talk` /
`hotkey_dashboard` attributes for convenient .connect().
"""

import ctypes
import ctypes.wintypes

from PyQt6.QtCore import QAbstractNativeEventFilter, QObject, pyqtSignal

WM_HOTKEY = 0x0312
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000

VK_J = 0x4A
VK_D = 0x44

HOTKEY_ID_TALK = 1
HOTKEY_ID_DASHBOARD = 2


class _HotkeySignals(QObject):
    hotkey_talk = pyqtSignal()
    hotkey_dashboard = pyqtSignal()


class GlobalHotkeyFilter(QAbstractNativeEventFilter):
    """Native event filter that turns WM_HOTKEY messages into Qt signals.

    Usage (all on the main thread, after QApplication exists):
        filter = GlobalHotkeyFilter()
        app.installNativeEventFilter(filter)
        filter.register()                      # prints a warning on conflicts
        app.aboutToQuit.connect(filter.unregister)
    """

    def __init__(self) -> None:
        super().__init__()
        self._signals = _HotkeySignals()
        self.hotkey_talk = self._signals.hotkey_talk
        self.hotkey_dashboard = self._signals.hotkey_dashboard
        self._registered_ids: list[int] = []

    def register(self) -> None:
        """Register Ctrl+Alt+J and Ctrl+Alt+D. Never raises."""
        hotkeys = [
            (HOTKEY_ID_TALK, VK_J, "Ctrl+Alt+J (talk to JARVIS)"),
            (HOTKEY_ID_DASHBOARD, VK_D, "Ctrl+Alt+D (show dashboard)"),
        ]
        try:
            user32 = ctypes.windll.user32
        except Exception as exc:  # noqa: BLE001 — non-Windows or weird env
            print(f"[Hotkeys] Global hotkeys unavailable: {exc}")
            return
        mods = MOD_CONTROL | MOD_ALT | MOD_NOREPEAT
        for hotkey_id, vk, label in hotkeys:
            try:
                if user32.RegisterHotKey(None, hotkey_id, mods, vk):
                    self._registered_ids.append(hotkey_id)
                else:
                    print(f"[Hotkeys] Couldn't register {label} — another app may be using it.")
            except Exception as exc:  # noqa: BLE001
                print(f"[Hotkeys] Couldn't register {label}: {exc}")

    def unregister(self) -> None:
        """Unregister whatever registered successfully. Never raises."""
        try:
            user32 = ctypes.windll.user32
        except Exception:  # noqa: BLE001
            return
        for hotkey_id in self._registered_ids:
            try:
                user32.UnregisterHotKey(None, hotkey_id)
            except Exception:  # noqa: BLE001
                pass
        self._registered_ids.clear()

    def nativeEventFilter(self, event_type, message):  # noqa: N802, ANN001
        if event_type == b"windows_generic_MSG":
            try:
                msg = ctypes.wintypes.MSG.from_address(int(message))
                if msg.message == WM_HOTKEY:
                    if msg.wParam == HOTKEY_ID_TALK:
                        self._signals.hotkey_talk.emit()
                    elif msg.wParam == HOTKEY_ID_DASHBOARD:
                        self._signals.hotkey_dashboard.emit()
            except Exception:  # noqa: BLE001 — a bad message must never crash the app
                pass
        return False, 0
