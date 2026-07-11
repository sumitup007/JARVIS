"""Always-listening trigger: double-clap OR the "hey jarvis" wake word.

Both detectors share a single microphone stream (only one app can usually hold
a mic stream at a time on Windows), so clap amplitude analysis and Vosk wake-word
spotting run off the same audio callback.
"""

import json
import time

import numpy as np
import sounddevice as sd
import vosk
from PyQt6.QtCore import QObject, pyqtSignal

from . import config
from .speech import _get_vosk_model

vosk.SetLogLevel(-1)


class VoiceActivationListener(QObject):
    activation_requested = pyqtSignal(str)  # "clap" or "wake_word"
    error = pyqtSignal(str)

    def __init__(self, samplerate: int = 16000, blocksize: int = 2000, parent=None) -> None:
        super().__init__(parent)
        self._samplerate = samplerate
        self._blocksize = blocksize
        self._stream: sd.RawInputStream | None = None

        self._clap_times: list[float] = []
        self._last_clap_time = 0.0

        self._wake_recognizer = None
        if config.WAKE_WORD:
            try:
                model = _get_vosk_model()
                grammar = json.dumps([config.WAKE_WORD, "[unk]"])
                self._wake_recognizer = vosk.KaldiRecognizer(model, samplerate, grammar)
            except Exception as exc:  # noqa: BLE001
                self.error.emit(f"Wake word disabled, couldn't load Vosk model: {exc}")

    def start(self) -> None:
        if self._stream is not None:
            return
        try:
            self._stream = sd.RawInputStream(
                channels=1,
                samplerate=self._samplerate,
                blocksize=self._blocksize,
                dtype="int16",
                callback=self._on_audio,
            )
            self._stream.start()
        except Exception as exc:  # noqa: BLE001
            self._stream = None
            self.error.emit(f"Could not open microphone for voice activation: {exc}")

    @property
    def is_listening(self) -> bool:
        return self._stream is not None

    def stop(self) -> None:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None

    def suspend(self) -> None:
        """Temporarily stop listening (e.g. while a conversation turn owns the mic)."""
        self.stop()

    def resume(self) -> None:
        self._clap_times.clear()
        if self._wake_recognizer is not None:
            self._wake_recognizer.Reset()
        self.start()

    def _on_audio(self, indata, frames, time_info, status) -> None:  # noqa: ANN001
        data = bytes(indata)
        self._check_clap(data)
        self._check_wake_word(data)

    def _check_clap(self, data: bytes) -> None:
        samples = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0
        volume = float(np.sqrt(np.mean(np.square(samples)))) if samples.size else 0.0
        now = time.time()

        if volume < config.CLAP_THRESHOLD:
            return
        if now - self._last_clap_time < config.CLAP_COOLDOWN_SEC:
            return

        self._last_clap_time = now
        self._clap_times = [t for t in self._clap_times if now - t < config.CLAP_WINDOW_SEC]
        self._clap_times.append(now)

        if len(self._clap_times) >= config.CLAPS_REQUIRED:
            self._clap_times.clear()
            self.activation_requested.emit("clap")

    def _check_wake_word(self, data: bytes) -> None:
        if self._wake_recognizer is None:
            return
        if self._wake_recognizer.AcceptWaveform(data):
            result = json.loads(self._wake_recognizer.Result())
            text = result.get("text", "")
            if text and config.WAKE_WORD in text:
                self.activation_requested.emit("wake_word")
