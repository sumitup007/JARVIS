"""Runs a listen -> think -> speak turn off the UI thread.

If JARVIS's reply ends in a question, it keeps listening for the answer
immediately, without requiring the wake word/clap/click again.
"""

import random

from PyQt6.QtCore import QThread, pyqtSignal

from . import speech
from .brain import Brain

MAX_FOLLOW_UPS = 4

WAKE_WORD_GREETINGS = [
    "Yes?",
    "I'm listening.",
    "At your service.",
    "Go ahead.",
    "How can I help?",
    "Yes, what do you need?",
    "Right here.",
    "What can I do for you?",
]


class ConversationWorker(QThread):
    state_changed = pyqtSignal(str)
    partial_transcript = pyqtSignal(str)
    transcript_ready = pyqtSignal(str)
    reply_ready = pyqtSignal(str)
    error = pyqtSignal(str)
    finished_turn = pyqtSignal()

    def __init__(self, brain: Brain, activation_source: str = "click", parent=None) -> None:
        super().__init__(parent)
        self._brain = brain
        self._activation_source = activation_source

    def run(self) -> None:
        had_error = False
        try:
            if self._activation_source == "wake_word":
                self.state_changed.emit("speaking")
                speech.speak(random.choice(WAKE_WORD_GREETINGS))

            for _ in range(1 + MAX_FOLLOW_UPS):
                self.state_changed.emit("listening")
                text = speech.listen_once(on_partial=self.partial_transcript.emit)
                if not text:
                    return

                self.transcript_ready.emit(text)
                self.state_changed.emit("thinking")
                reply = self._brain.ask(text)
                self.reply_ready.emit(reply)

                is_local = (self._brain.last_backend or "").startswith("ollama")
                speaking_state = "speaking_local" if is_local else "speaking"
                self.state_changed.emit(speaking_state)
                speech.speak(reply)

                if not reply.strip().endswith("?"):
                    return
                # JARVIS asked a follow-up question — keep listening without
                # requiring the wake word/clap/click again.
        except speech.SpeechRecognitionError as exc:
            had_error = True
            self.error.emit(str(exc))
        except Exception as exc:  # noqa: BLE001
            had_error = True
            self.error.emit(f"JARVIS hit an error: {exc}")
        finally:
            if not had_error:
                self.state_changed.emit("idle")
            self.finished_turn.emit()


class AnnounceWorker(QThread):
    """Speaks one unprompted announcement (e.g. a reminder firing) off the UI thread.

    No listening, no brain — just TTS. main.py suspends voice activation before
    starting it and resumes on `finished`.
    """

    state_changed = pyqtSignal(str)
    error = pyqtSignal(str)

    def __init__(self, text: str, parent=None) -> None:
        super().__init__(parent)
        self._text = text

    def run(self) -> None:
        try:
            self.state_changed.emit("speaking")
            speech.speak(self._text)
            self.state_changed.emit("idle")
        except Exception as exc:  # noqa: BLE001
            self.error.emit(f"Couldn't speak announcement: {exc}")
            self.state_changed.emit("idle")


class ModelLoadWorker(QThread):
    """Loads a backend's model into memory off the UI thread (see Brain.warm_up)."""

    loaded = pyqtSignal(str)        # backend name
    failed = pyqtSignal(str, str)   # backend name, error message

    def __init__(self, brain, backend: str, parent=None) -> None:
        super().__init__(parent)
        self._brain = brain
        self._backend = backend

    def run(self) -> None:
        try:
            self._brain.warm_up(self._backend)
            self.loaded.emit(self._backend)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(self._backend, str(exc))


class TextCommandWorker(QThread):
    """Sends one typed command (from the dashboard's command line) to the brain.

    No speech I/O — text in, text out.
    """

    reply_ready = pyqtSignal(str)
    error = pyqtSignal(str)

    def __init__(self, brain: Brain, text: str, parent=None) -> None:
        super().__init__(parent)
        self._brain = brain
        self._text = text

    def run(self) -> None:
        try:
            reply = self._brain.ask(self._text)
            self.reply_ready.emit(reply)
        except Exception as exc:  # noqa: BLE001
            self.error.emit(f"JARVIS hit an error: {exc}")
