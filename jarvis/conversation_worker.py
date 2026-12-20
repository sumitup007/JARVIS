"""Runs a conversation off the UI thread: listen -> think -> speak, repeated.

With config.ALWAYS_LISTEN (the default) it's a real conversation: after each
reply JARVIS keeps listening (no wake word needed) until you've been quiet for
config.CONVERSATION_TIMEOUT_SEC or say something like "that's all", and you
can talk over JARVIS to interrupt it (duplex.py tells your voice from its
own). With it off: one request per activation, plus your answer when JARVIS's
reply is itself a question.
"""

import random
import time

from PyQt6.QtCore import QThread, pyqtSignal

from . import config, duplex, speech
from .brain import Brain

MAX_FOLLOW_UPS = 4            # without ALWAYS_LISTEN: answers to JARVIS's own questions
MAX_CONVERSATION_TURNS = 40   # with it: a safety cap far beyond any real conversation
ECHO_TAIL_SEC = 0.35          # ignored when listening right after JARVIS spoke


def _greetings() -> list[str]:
    lines = ["Yes?", "I'm listening.", "Go ahead.", "How can I help?", "Right here.",
             "What can I do for you?"]
    for title in config.USER_TITLES:
        lines += [f"Yes, {title}?", f"At your service, {title}.", f"Go ahead, {title}.",
                  f"I'm listening, {title}."]
    lines.append(f"Yes, {config.USER_NAME}?")
    return lines


WAKE_WORD_GREETINGS = _greetings()


def _can_barge_in(ear) -> bool:
    return config.ALWAYS_LISTEN and config.BARGE_IN and ear is not None and ear.running


class ConversationWorker(QThread):
    state_changed = pyqtSignal(str)
    partial_transcript = pyqtSignal(str)
    transcript_ready = pyqtSignal(str)
    reply_ready = pyqtSignal(str)
    error = pyqtSignal(str)
    finished_turn = pyqtSignal()

    def __init__(self, brain: Brain, activation_source: str = "click", ear=None,
                 first_text: str | None = None, wake_audio: list[bytes] | None = None,
                 keep_going=None, parent=None) -> None:
        """`ear` is the always-open mic (VoiceActivationListener); `first_text`
        a request already heard (open mic, or said over JARVIS); `wake_audio`
        the audio up to the wake word, which may hold the request too;
        `keep_going()` False ends the conversation (e.g. JARVIS went to sleep)."""
        super().__init__(parent)
        self._brain = brain
        self._activation_source = activation_source
        self._ear = ear
        self._first_text = first_text
        self._wake_audio = wake_audio
        self._keep_going = keep_going or (lambda: True)
        self._conversation = config.ALWAYS_LISTEN

    def run(self) -> None:
        had_error = False
        try:
            text = self._first_text or self._request_from_wake_word()
            if self._activation_source in ("wake_word", "barge_in") and not text:
                self._greet()  # "Yes, sir?" — they called, or talked over an announcement
            limit = MAX_CONVERSATION_TURNS if self._conversation else 1 + MAX_FOLLOW_UPS
            turns = 0
            while turns < limit:
                if text is None:
                    text = self._listen(after_reply=turns > 0)
                    if text is None:
                        return
                text = duplex.strip_wake_word(text)
                if not text:  # just "hey jarvis", mid-conversation
                    self._greet()
                    text = None
                    continue

                self.transcript_ready.emit(text)
                if self._conversation and duplex.is_dismissal(text):
                    self.state_changed.emit("speaking")
                    speech.speak(duplex.dismissal_reply())
                    return
                turns += 1
                self.state_changed.emit("thinking")
                reply = self._brain.ask(text)
                self.reply_ready.emit(reply)

                interruption = self._say(reply)
                if not self._keep_going():
                    return  # e.g. "go to sleep"
                if interruption is None:  # said in full
                    if not self._conversation and not reply.strip().endswith("?"):
                        return
                    # JARVIS asked a follow-up question, or we're in a
                    # conversation: keep listening without the wake word.
                    text = None
                    continue
                kind, said = interruption
                if kind == "stop":
                    return
                if kind == "listen":
                    self._greet()  # stopped mid-sentence for them: "Go ahead, sir."
                text = said or None  # a new request, or (None) listen for one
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

    def _source(self):
        return self._ear if self._ear is not None and self._ear.running else None

    def _greet(self) -> None:
        self.state_changed.emit("speaking")
        speech.speak(random.choice(WAKE_WORD_GREETINGS))

    def _request_from_wake_word(self) -> str | None:
        """A request said in the same breath as the wake word ("hey jarvis,
        what time is it"), or still being said when the wake word was noticed."""
        if self._activation_source != "wake_word" or not self._wake_audio:
            return None
        try:
            request = duplex.after_wake_word(speech.transcribe(self._wake_audio))
        except Exception as exc:  # noqa: BLE001 — just greet and listen instead
            print(f"[Conversation] couldn't read the wake-word audio: {exc}")
            return None
        if request and any(duplex._meaningful(w) for w in duplex.words(request)):
            return request
        if self._source() is not None and self._ear.voice_active:
            return speech.listen_once(timeout=0.8, source=self._ear,
                                      on_partial=self.partial_transcript.emit)
        return None

    def _listen(self, after_reply: bool) -> str | None:
        """The user's next request; None if they don't say anything in time."""
        if after_reply and self._conversation:
            wait = config.CONVERSATION_TIMEOUT_SEC
        else:
            wait = config.VOSK_LISTEN_TIMEOUT_SEC
        deadline = time.monotonic() + wait
        while (remaining := deadline - time.monotonic()) > 0.3:
            self.state_changed.emit("listening")
            text = speech.listen_once(
                timeout=remaining,
                source=self._source(),
                on_partial=self.partial_transcript.emit,
                on_speech=lambda: self.state_changed.emit("hearing"),
                skip_sec=ECHO_TAIL_SEC if after_reply else 0.0,
            )
            if not text:
                continue  # a cough, a door: keep waiting until the deadline
            if after_reply and duplex.is_echo(text, speech.last_spoken):
                print(f"[Duplex] ignored my own voice: {text!r}")
                self.partial_transcript.emit("")
                continue
            return text
        return None

    def _say(self, reply: str) -> tuple[str, str] | None:
        """Speak `reply`. None if it was said in full; if the user talked over
        it, what they meant (duplex.parse_interruption)."""
        is_local = (self._brain.last_backend or "").startswith("ollama")
        self.state_changed.emit("speaking_local" if is_local else "speaking")
        if not _can_barge_in(self._ear):
            speech.speak(reply)
            return None
        with duplex.BargeInMonitor(self._ear, speech._spoken_form(reply)) as monitor:
            if speech.speak(reply, stop=monitor.interrupted):
                return None
            self.state_changed.emit("hearing")
            return monitor.result()


class AnnounceWorker(QThread):
    """Speaks one unprompted announcement (e.g. a reminder firing) off the UI thread.

    No brain. main.py suspends wake-word detection before starting it and
    resumes on `finished`. With ALWAYS_LISTEN the user can talk over it:
    `interruption` then says what they meant (duplex.parse_interruption).
    """

    state_changed = pyqtSignal(str)
    error = pyqtSignal(str)

    def __init__(self, text: str, ear=None, source: str = "", parent=None) -> None:
        super().__init__(parent)
        self._text = text
        self._ear = ear
        self.source = source  # who's talking: "agent" for the screen agent's lines
        self.interruption: tuple[str, str] | None = None

    def run(self) -> None:
        try:
            self.state_changed.emit("speaking")
            if _can_barge_in(self._ear):
                with duplex.BargeInMonitor(self._ear, speech._spoken_form(self._text)) as monitor:
                    if not speech.speak(self._text, stop=monitor.interrupted):
                        self.state_changed.emit("hearing")
                        self.interruption = monitor.result()
            else:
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
