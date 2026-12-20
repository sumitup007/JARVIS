"""The always-open microphone: double-clap / "hey jarvis" detection, and the
one audio stream everything else listens through.

Opening a mic stream per turn loses the first syllables and fights other apps
for the device, so there's one stream for JARVIS's whole run:

- while idle it listens for a double clap or the wake word (and, with
  config.OPEN_MIC, for any sentence at all);
- whatever else needs audio — hearing a request (speech.listen_once) or
  noticing the user talking over JARVIS (duplex.BargeInMonitor) — gets its
  own copy of the stream through tap();
- `level` and `voice_active` drive the HUD's "who's speaking" display.

suspend()/resume() turn only the clap/wake detection off and on (a
conversation owns the mic meanwhile); the stream stays open. Detection runs
on its own thread, never in the audio callback, so a slow recognizer can't
make the stream drop audio.
"""

import json
import queue
import threading
import time
from collections import deque

import numpy as np
import sounddevice as sd
import vosk
from PyQt6.QtCore import QObject, pyqtSignal

from . import config, duplex, speech

vosk.SetLogLevel(-1)

RING_SEC = 6.0           # recent audio kept for "hey jarvis, <request>" in one breath
RESUME_GUARD_SEC = 0.6   # after resuming, ignore this long (JARVIS's last word echoing)
VOICE_HOLD_SEC = 0.35    # voice_active stays true this long after the last loud block
LEVEL_FULL_SCALE = 3000  # mean |sample| that shows as a full level meter


class VoiceActivationListener(QObject):
    activation_requested = pyqtSignal(str)  # "clap" or "wake_word"
    utterance_heard = pyqtSignal(str)       # open mic: a sentence said without the wake word
    error = pyqtSignal(str)

    def __init__(self, samplerate: int = 16000, blocksize: int = 2000, parent=None) -> None:
        super().__init__(parent)
        self._samplerate = samplerate
        self._blocksize = blocksize
        self._stream: sd.RawInputStream | None = None

        self._detecting = False
        self._reset_pending = True
        self._ignore_until = 0.0
        self._detect_queue: queue.Queue = queue.Queue(maxsize=80)  # ~10 s of blocks
        self._detector: threading.Thread | None = None

        self._taps: list[queue.Queue] = []
        self._taps_lock = threading.Lock()
        self._ring: deque[bytes] = deque(maxlen=int(RING_SEC * samplerate / blocksize))
        self._ring_lock = threading.Lock()
        self._wake_audio: list[bytes] | None = None

        self.level = 0.0  # 0..1, the latest block's loudness (HUD meter)
        self._last_voice = 0.0

        self._clap_times: list[float] = []
        self._last_clap_time = 0.0

        self._wake_recognizer = None
        self._open_mic_recognizer = None
        if config.WAKE_WORD or config.OPEN_MIC:
            try:
                model = speech._get_vosk_model()
                if config.WAKE_WORD:
                    grammar = json.dumps([config.WAKE_WORD, "[unk]"])
                    self._wake_recognizer = vosk.KaldiRecognizer(model, samplerate, grammar)
                if config.OPEN_MIC:
                    self._open_mic_recognizer = vosk.KaldiRecognizer(model, samplerate)
            except Exception as exc:  # noqa: BLE001
                print(f"[Voice activation] Wake word disabled, couldn't load Vosk model: {exc}")

    # -- Stream ------------------------------------------------------------------

    def start(self) -> None:
        if self._stream is None:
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
                return
        if self._detector is None:
            self._detector = threading.Thread(target=self._detect_loop, daemon=True, name="voice-activation")
            self._detector.start()
        self.resume()

    def stop(self) -> None:
        self._detecting = False
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None

    @property
    def running(self) -> bool:
        """The microphone stream is open (tap() works)."""
        return self._stream is not None

    @property
    def is_listening(self) -> bool:
        """Waiting for a clap / the wake word (not in a conversation)."""
        return self._stream is not None and self._detecting

    @property
    def voice_active(self) -> bool:
        """Someone (or something) is talking near the mic right now."""
        return time.monotonic() - self._last_voice < VOICE_HOLD_SEC

    def suspend(self) -> None:
        """Stop reacting to claps / the wake word (a conversation has the mic)."""
        self._detecting = False

    def resume(self) -> None:
        if self._stream is None:
            self.start()  # the mic failed earlier (unplugged?): try again
            return
        self._reset_pending = True
        self._ignore_until = time.monotonic() + RESUME_GUARD_SEC
        self._detecting = True

    # -- Sharing the stream --------------------------------------------------------

    def tap(self) -> queue.Queue:
        """A queue that gets every audio block (bytes) from now on. untap() it when done."""
        if self._stream is None:
            raise speech.SpeechRecognitionError("The microphone isn't available.")
        q: queue.Queue = queue.Queue()
        with self._taps_lock:
            self._taps.append(q)
        return q

    def untap(self, q: queue.Queue | None) -> None:
        with self._taps_lock:
            if q in self._taps:
                self._taps.remove(q)

    def take_wake_audio(self) -> list[bytes] | None:
        """The last few seconds of audio up to the latest wake word (once)."""
        audio, self._wake_audio = self._wake_audio, None
        return audio

    def _on_audio(self, indata, frames, time_info, status) -> None:  # noqa: ANN001
        # PortAudio's thread: no recognition here, only fan the block out.
        data = bytes(indata)
        now = time.monotonic()
        samples = np.frombuffer(data, dtype=np.int16)
        loudness = float(np.abs(samples).mean()) if samples.size else 0.0
        self.level = min(1.0, loudness / LEVEL_FULL_SCALE)
        if loudness > config.VOSK_VOICE_THRESHOLD:
            self._last_voice = now
        with self._ring_lock:
            self._ring.append(data)
        with self._taps_lock:
            taps = tuple(self._taps)
        for q in taps:
            q.put(data)
        if self._detecting:
            try:
                self._detect_queue.put_nowait((now, data))
            except queue.Full:
                pass  # detection fell behind: skip a block rather than stall the stream

    # -- Detection (own thread) ------------------------------------------------------

    def _detect_loop(self) -> None:
        while True:
            now, data = self._detect_queue.get()
            if not self._detecting or now < self._ignore_until:
                continue
            if self._reset_pending:
                self._reset_pending = False
                self._clap_times.clear()
                for rec in (self._wake_recognizer, self._open_mic_recognizer):
                    if rec is not None:
                        rec.Reset()
            try:
                self._check_clap(now, data)
                self._check_wake_word(data)
                self._check_open_mic(data)
            except Exception as exc:  # noqa: BLE001 — keep listening
                print(f"[Voice activation] {exc}")

    def _check_clap(self, now: float, data: bytes) -> None:
        samples = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0
        volume = float(np.sqrt(np.mean(np.square(samples)))) if samples.size else 0.0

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
                # The recognizer reports the wake word when the sentence ends,
                # so a request said in the same breath is in this audio.
                with self._ring_lock:
                    self._wake_audio = list(self._ring)
                self.activation_requested.emit("wake_word")

    def _check_open_mic(self, data: bytes) -> None:
        rec = self._open_mic_recognizer
        if rec is None or not rec.AcceptWaveform(data):
            return
        text = json.loads(rec.Result()).get("text", "").strip()
        if not text or duplex.after_wake_word(text) is not None:
            return  # silence, or the wake word (handled by the wake recognizer)
        if speech.is_speaking() or duplex.is_echo(text, speech.last_spoken):
            return  # JARVIS hearing itself
        if sum(duplex._meaningful(w) for w in duplex.words(text)) < 2:
            return  # a cough, "hm", a single stray word
        self.utterance_heard.emit(text)
