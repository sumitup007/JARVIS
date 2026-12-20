"""Speech I/O: offline Vosk for speech-to-text.

Text-to-speech prefers a natural-sounding edge-tts neural voice and falls
back to the local SAPI5 voice if there's no internet or edge-tts fails.
"""

import asyncio
import contextlib
import ctypes
import hashlib
import json
import os
import queue
import re
import tempfile
import threading
import time

import numpy as np
import pyttsx3
import sounddevice as sd
import vosk

from . import config

vosk.SetLogLevel(-1)

_vosk_model = None
_speaking = threading.Event()  # JARVIS's voice is coming out of the speakers right now
last_spoken = ""  # what JARVIS said last, as spoken (to recognize its own echo)
MAX_UTTERANCE_SEC = 30.0  # one spoken request is cut off after this long


def is_speaking() -> bool:
    return _speaking.is_set()


def _new_tts_engine():
    # A fresh engine per call: speech runs on whichever worker thread is
    # active, and a pyttsx3/SAPI engine reused across threads goes silent
    # after its first runAndWait().
    engine = pyttsx3.init()
    engine.setProperty("rate", config.TTS_RATE)
    if config.TTS_VOICE_HINT:
        for voice in engine.getProperty("voices"):
            if config.TTS_VOICE_HINT in voice.name.lower():
                engine.setProperty("voice", voice.id)
                break
    return engine


def _speak_sapi_fallback(text: str, stop: threading.Event | None = None) -> bool:
    engine = _new_tts_engine()
    cut = False

    def on_word(name, location, length) -> None:  # noqa: ANN001
        nonlocal cut
        if stop.is_set() and not cut:
            cut = True
            engine.stop()  # ends runAndWait() after the current word

    if stop is not None:
        engine.connect("started-word", on_word)
    _speaking.set()
    try:
        engine.say(text)
        engine.runAndWait()
    finally:
        _speaking.clear()
        engine.stop()
    return not cut


def _play_mp3(path: str, stop: threading.Event | None = None) -> bool:
    """Play an MP3 via MCI; False if `stop` was set and cut it short. Raises
    on any MCI error so speak() can fall back to SAPI instead of failing
    silently."""
    winmm = ctypes.windll.winmm
    alias = "jarvis_tts"

    def mci(command: str) -> str:
        buf = ctypes.create_unicode_buffer(128)
        rc = winmm.mciSendStringW(command, buf, 128, None)
        if rc:
            err = ctypes.create_unicode_buffer(256)
            winmm.mciGetErrorStringW(rc, err, 256)
            raise RuntimeError(f"MCI error {rc}: {err.value}")
        return buf.value

    winmm.mciSendStringW(f"close {alias}", None, 0, None)  # clear any stale alias
    mci(f'open "{path}" type mpegvideo alias {alias}')
    _speaking.set()
    try:
        if stop is None:
            mci(f"play {alias} wait")
            return True
        # Play asynchronously and poll, so playback can stop mid-sentence.
        mci(f"set {alias} time format milliseconds")
        length = int(mci(f"status {alias} length") or 0) / 1000
        mci(f"play {alias}")
        started = time.monotonic()
        deadline = started + (length or 60) + 2
        while time.monotonic() < deadline:
            if stop.wait(0.04):
                winmm.mciSendStringW(f"stop {alias}", None, 0, None)
                return False
            if mci(f"status {alias} mode") != "playing" and time.monotonic() - started > 0.3:
                return True
        return True
    finally:
        _speaking.clear()
        winmm.mciSendStringW(f"close {alias}", None, 0, None)


async def _synthesize(text: str, path: str) -> None:
    import edge_tts

    communicate = edge_tts.Communicate(
        text, voice=config.EDGE_TTS_VOICE,
        rate=config.EDGE_TTS_RATE, pitch=config.EDGE_TTS_PITCH,
    )
    await communicate.save(path)
    if os.path.getsize(path) == 0:
        raise RuntimeError("edge-tts returned no audio")


# -- Phrase cache: instant playback for short, frequent lines -----------------
# The first request to the speech service occasionally stalls for several
# seconds; caching short phrases (and pre-synthesizing the wake greetings and
# ready line at startup) means the most frequent lines never wait on it.

_CACHEABLE_CHARS = 80
_CACHE_MAX_FILES = 300


def _cache_path(text: str):
    key = f"{config.EDGE_TTS_VOICE}|{config.EDGE_TTS_RATE}|{config.EDGE_TTS_PITCH}|{text}"
    return config.TTS_CACHE_DIR / f"{hashlib.sha1(key.encode('utf-8')).hexdigest()}.mp3"


def _store_in_cache(tmp_path: str, cache_path) -> None:
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        os.replace(tmp_path, cache_path)
        files = sorted(cache_path.parent.glob("*.mp3"), key=lambda p: p.stat().st_mtime)
        for old in files[:-_CACHE_MAX_FILES]:
            old.unlink(missing_ok=True)
    except OSError:
        pass


def _speak_edge(text: str, stop: threading.Event | None = None) -> bool:
    cached = _cache_path(text) if len(text) <= _CACHEABLE_CHARS else None
    if cached is not None and cached.exists():
        return _play_mp3(str(cached), stop)
    fd, tmp = tempfile.mkstemp(suffix=".mp3")
    os.close(fd)
    try:
        asyncio.run(_synthesize(text, tmp))
        if stop is not None and stop.is_set():
            return False  # interrupted while the audio was being made
        finished = _play_mp3(tmp, stop)
        if cached is not None:
            _store_in_cache(tmp, cached)
        return finished
    finally:
        try:
            os.remove(tmp)  # already gone if it was moved into the cache
        except OSError:
            pass


def prewarm(phrases) -> None:
    """Synthesize fixed phrases (wake greetings, the ready line) into the cache
    in the background, so they play instantly the first time they're needed."""
    def run() -> None:
        for phrase in phrases:
            text = _spoken_form(phrase)
            path = _cache_path(text)
            if not text or len(text) > _CACHEABLE_CHARS or path.exists():
                continue
            fd, tmp = tempfile.mkstemp(suffix=".mp3")
            os.close(fd)
            try:
                asyncio.run(_synthesize(text, tmp))
                _store_in_cache(tmp, path)
            except Exception:  # noqa: BLE001 — offline: they'll synthesize on use
                return
            finally:
                try:
                    os.remove(tmp)
                except OSError:
                    pass

    threading.Thread(target=run, daemon=True, name="tts-prewarm").start()


# -- Saying replies the way a person would ------------------------------------

_MD_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_URL = re.compile(r"\bhttps?://\S+")
# Windows paths: folder names may contain spaces, the final segment may not.
_WIN_PATH = re.compile(r"\b[A-Za-z]:\\(?:[^\\\s\"'<>|]+(?: [^\\\s\"'<>|]+)*\\)*[^\\\s\"'<>|]*")
_MD_MARKUP = re.compile(r"\*\*|__|`+|^\s*#{1,6}\s*|^\s*(?:[-*•]|\d+[.)])\s+", re.MULTILINE)
_SYMBOLS = re.compile("[←-⇿⌀-⏿─-➿⬀-⯿️\U0001f000-\U0001faff]")
_ABBREVIATIONS = (("e.g.", "for example"), ("i.e.", "that is"), ("etc.", "and so on."), ("vs.", "versus"))
_USER_FOLDERS = {"pictures", "documents", "downloads", "desktop", "music", "videos"}
_TRAILING = ".,;:!?)"


def _url_phrase(match: re.Match) -> str:
    raw = match.group(0)
    url = raw.rstrip(_TRAILING)
    domain = url.split("://", 1)[1].split("/", 1)[0].removeprefix("www.")
    return domain + raw[len(url):]  # "youtube.com", keeping any sentence punctuation


def _path_phrase(match: re.Match) -> str:
    raw = match.group(0)
    path = raw.rstrip(_TRAILING)
    parts = [p for p in re.split(r"[\\/]", path) if p and not p.endswith(":")]
    if parts and "." in parts[-1]:
        parts = parts[:-1]  # a file: talk about where it is
    if not parts:
        return "that folder" + raw[len(path):]
    folder, parent = parts[-1], (parts[-2] if len(parts) > 1 else "")
    if folder.lower() in _USER_FOLDERS:
        phrase = f"your {folder} folder"
    elif parent.lower() in _USER_FOLDERS:
        phrase = f"the {folder} folder in your {parent}"
    else:
        phrase = f"the {folder} folder"
    return phrase + raw[len(path):]


def speakable(text: str) -> str:
    """The reply as JARVIS should say it. The dashboard still shows the full
    text; speech drops markdown, emoji and symbols, and turns file paths and
    URLs into what a person would say ("the JARVIS folder in your Pictures",
    "youtube.com") instead of reading them out character by character."""
    text = _MD_LINK.sub(r"\1", text)
    text = _URL.sub(_url_phrase, text)
    text = _WIN_PATH.sub(_path_phrase, text)
    text = _MD_MARKUP.sub("", text).replace("*", "")
    text = _SYMBOLS.sub("", text)
    for short, spoken in _ABBREVIATIONS:
        text = re.sub(re.escape(short), spoken, text, flags=re.IGNORECASE)
    # Line breaks become sentence breaks rather than run-on speech.
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    text = " ".join(ln if ln[-1] in ".!?:;," else ln + "." for ln in lines)
    return re.sub(r"\s{2,}", " ", text).strip()


def _say_user_name(text: str) -> str:
    """Swap the written user name for its spoken form ("SUMITUP" -> "Sumit up")."""
    name = re.escape(config.USER_NAME)
    return re.sub(rf"\b{name}\b", config.USER_NAME_SPOKEN, text, flags=re.IGNORECASE)


def _spoken_form(text: str) -> str:
    """Exactly what speak() says for `text` (so prewarmed phrases hit the cache)."""
    return _say_user_name(speakable(text))


def speak(text: str, stop: threading.Event | None = None) -> bool:
    """Blocking text-to-speech: a natural neural voice (edge-tts,
    JARVIS_EDGE_TTS_VOICE), with the offline Windows SAPI5 voice as fallback.

    Setting `stop` (e.g. duplex.BargeInMonitor.interrupted, when the user
    talks over JARVIS) cuts it short; returns False if that happened."""
    global last_spoken
    text = _spoken_form(text or "")
    if not text:
        return True
    last_spoken = text
    try:
        return _speak_edge(text, stop)
    except Exception as exc:  # noqa: BLE001
        if stop is not None and stop.is_set():
            return False
        print(f"[Speech] edge-tts failed ({type(exc).__name__}: {str(exc)[:120]}); using offline voice")
        return _speak_sapi_fallback(text, stop)


class SpeechRecognitionError(Exception):
    pass


def _get_vosk_model() -> vosk.Model:
    global _vosk_model
    if _vosk_model is None:
        if not config.VOSK_MODEL_PATH.exists():
            raise SpeechRecognitionError(
                f"Vosk model not found at {config.VOSK_MODEL_PATH}. Download one from "
                "https://alphacephei.com/vosk/models and unzip it there."
            )
        _vosk_model = vosk.Model(str(config.VOSK_MODEL_PATH))
    return _vosk_model


def listen_once(
    timeout: float = config.VOSK_LISTEN_TIMEOUT_SEC,
    silence_timeout: float = config.VOSK_SILENCE_TIMEOUT_SEC,
    on_partial=None,
    source=None,
    on_speech=None,
    skip_sec: float = 0.0,
    max_sec: float = MAX_UTTERANCE_SEC,
) -> str | None:
    """Blocking single-utterance capture using the local, offline Vosk engine.

    `timeout` is how long to wait for the user to start talking; once they
    have, it listens until `silence_timeout` seconds of quiet (or `max_sec`),
    so a long sentence is never cut off mid-way.

    `source` is the always-open microphone (voice_activation's listener);
    without one this opens the mic itself. `skip_sec` ignores the first
    moments (the tail of JARVIS's own voice). `on_speech()` is called once
    when the user starts talking; `on_partial(text)` with the live transcript
    as it firms up, so a caller can mirror it somewhere in real time.

    Returns the recognized text, or None if nothing intelligible was heard.
    Raises SpeechRecognitionError if the model or microphone isn't available.
    """
    model = _get_vosk_model()
    samplerate = config.VOSK_SAMPLE_RATE
    recognizer = vosk.KaldiRecognizer(model, samplerate)

    if source is not None:
        audio_queue = source.tap()
        stream = contextlib.nullcontext()
    else:
        audio_queue: queue.Queue[bytes] = queue.Queue()

        def callback(indata, frames, time_info, status) -> None:  # noqa: ANN001
            audio_queue.put(bytes(indata))

        try:
            stream = sd.RawInputStream(
                samplerate=samplerate,
                blocksize=4000,
                dtype="int16",
                channels=1,
                callback=callback,
            )
        except Exception as exc:  # noqa: BLE001
            raise SpeechRecognitionError(f"Could not open microphone: {exc}") from exc

    heard_speech = False
    start = time.monotonic()
    speech_start = last_voice = start
    last_partial = ""
    try:
        with stream:
            while True:
                now = time.monotonic()
                if not heard_speech and now - start > timeout:
                    break
                if heard_speech and (now - last_voice > silence_timeout or now - speech_start > max_sec):
                    break
                try:
                    data = audio_queue.get(timeout=0.2)
                except queue.Empty:
                    continue
                if now - start < skip_sec:
                    continue

                recognizer.AcceptWaveform(data)

                if on_partial is not None:
                    partial = json.loads(recognizer.PartialResult()).get("partial", "").strip()
                    if partial and partial != last_partial:
                        last_partial = partial
                        on_partial(partial)

                samples = np.frombuffer(data, dtype=np.int16)
                volume = float(np.abs(samples).mean()) if samples.size else 0.0
                if volume > config.VOSK_VOICE_THRESHOLD:
                    last_voice = time.monotonic()
                    if not heard_speech:
                        heard_speech, speech_start = True, last_voice
                        if on_speech is not None:
                            on_speech()
    finally:
        if source is not None:
            source.untap(audio_queue)

    result = json.loads(recognizer.FinalResult())
    text = result.get("text", "").strip()
    return text or None


def transcribe(blocks) -> str:
    """Transcribe recorded audio (16 kHz mono int16 blocks)."""
    recognizer = vosk.KaldiRecognizer(_get_vosk_model(), config.VOSK_SAMPLE_RATE)
    parts = []
    for block in blocks:
        if recognizer.AcceptWaveform(block):
            parts.append(json.loads(recognizer.Result()).get("text", ""))
    parts.append(json.loads(recognizer.FinalResult()).get("text", ""))
    return " ".join(p for p in parts if p).strip()
