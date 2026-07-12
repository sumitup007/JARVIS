"""Main-thread Qt desktop services (screenshots, clipboard) for brain tools.

Brain tools run on WORKER threads, but grabbing the screen and reading the
clipboard must happen on the Qt MAIN thread. MainThreadServices bridges the
two: the worker-facing methods (take_screenshot / read_clipboard) emit a
queued signal carrying a per-call request dict, then block on a
threading.Event (5s timeout) until the main-thread slot fills in the result.

Create the ONE instance on the main thread (main.py does), then hand it to
Brain — its public methods are safe to call from any worker thread and, per
the house tool style, always return a spoken-English sentence and never raise.
"""

import datetime
import threading
from pathlib import Path

from PyQt6.QtCore import QObject, pyqtSignal, pyqtSlot
from PyQt6.QtWidgets import QApplication

RESULT_TIMEOUT_SEC = 5.0
CLIPBOARD_PREVIEW_CHARS = 800


class MainThreadServices(QObject):
    # Each request is a dict {"event": threading.Event, "result": str|None}.
    # Emitted from a worker thread -> AutoConnection delivers it queued on the
    # main thread, where the slots below do the actual Qt work.
    _screenshot_requested = pyqtSignal(object)
    _clipboard_requested = pyqtSignal(object)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        # Instance attribute (not hard-coded in the slot) so tests can point
        # screenshots somewhere disposable.
        self.screenshot_dir = Path.home() / "Pictures" / "JARVIS"
        self._screenshot_requested.connect(self._do_screenshot)
        self._clipboard_requested.connect(self._do_read_clipboard)

    # -- Worker-thread API (what the brain tools call) ----------------------

    def take_screenshot(self) -> str:
        return self._request(self._screenshot_requested)

    def read_clipboard(self) -> str:
        return self._request(self._clipboard_requested)

    def _request(self, signal) -> str:
        request = {"event": threading.Event(), "result": None}
        try:
            signal.emit(request)
        except Exception as exc:  # noqa: BLE001
            return f"I couldn't reach the desktop services: {exc}"
        if not request["event"].wait(RESULT_TIMEOUT_SEC):
            return "That desktop action timed out — the interface may be busy."
        return request["result"] or "Something went wrong with that desktop action."

    # -- Main-thread slots ---------------------------------------------------

    @pyqtSlot(object)
    def _do_screenshot(self, request) -> None:
        try:
            screen = QApplication.primaryScreen()
            if screen is None:
                request["result"] = "I couldn't access the screen to take a screenshot."
            else:
                pixmap = screen.grabWindow(0)
                self.screenshot_dir.mkdir(parents=True, exist_ok=True)
                stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
                path = self.screenshot_dir / f"screenshot-{stamp}.png"
                if pixmap.save(str(path), "PNG"):
                    request["result"] = f"Screenshot saved to {path}"
                else:
                    request["result"] = "I captured the screen but couldn't save the image file."
        except Exception as exc:  # noqa: BLE001
            request["result"] = f"I couldn't take a screenshot: {exc}"
        finally:
            request["event"].set()

    @pyqtSlot(object)
    def _do_read_clipboard(self, request) -> None:
        try:
            clipboard = QApplication.clipboard()
            text = clipboard.text() if clipboard is not None else ""
            if text and text.strip():
                request["result"] = f"The clipboard contains: {text[:CLIPBOARD_PREVIEW_CHARS]}"
            else:
                request["result"] = "The clipboard is empty or has no text."
        except Exception as exc:  # noqa: BLE001
            request["result"] = f"I couldn't read the clipboard: {exc}"
        finally:
            request["event"].set()
