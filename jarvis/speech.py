"""Speech I/O: offline Vosk for speech-to-text.

Text-to-speech prefers a natural-sounding edge-tts neural voice and falls
back to the local SAPI5 voice if there's no internet or edge-tts fails.
"""

import asyncio
import ctypes
import json
import os
import queue
import re
import tempfile
import time

import numpy as np
import pyttsx3
import sounddevice as sd
import vosk

from . import config

vosk.SetLogLevel(-1)

_vosk_model = None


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


def _speak_sapi_fallback(text: str) -> None:
    engine = _new_tts_engine()
    try:
        engine.say(text)
        engine.runAndWait()
    finally:
        engine.stop()


def _play_mp3(path: str) -> None:
    """Play an MP3 via MCI. Raises on any MCI error so speak() can fall back
    to SAPI instead of failing silently."""
    winmm = ctypes.windll.winmm
    alias = "jarvis_tts"

    def mci(command: str) -> None:
        rc = winmm.mciSendStringW(command, None, 0, None)
        if rc:
            buf = ctypes.create_unicode_buffer(256)
            winmm.mciGetErrorStringW(rc, buf, 256)
            raise RuntimeError(f"MCI error {rc}: {buf.value}")

    winmm.mciSendStringW(f"close {alias}", None, 0, None)  # clear any stale alias
    mci(f'open "{path}" type mpegvideo alias {alias}')
    try:
        mci(f"play {alias} wait")
    finally:
        winmm.mciSendStringW(f"close {alias}", None, 0, None)


async def _speak_edge_async(text: str) -> None:
    import edge_tts

    fd, path = tempfile.mkstemp(suffix=".mp3")
    os.close(fd)
    try:
        communicate = edge_tts.Communicate(text, voice=config.EDGE_TTS_VOICE)
        await communicate.save(path)
        _play_mp3(path)
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def _say_user_name(text: str) -> str:
    """Swap the written user name for its spoken form ("SUMITUP" -> "Sumit up")."""
    name = re.escape(config.USER_NAME)
    return re.sub(rf"\b{name}\b", config.USER_NAME_SPOKEN, text, flags=re.IGNORECASE)


def speak(text: str) -> None:
    """Blocking text-to-speech: edge-tts neural voice (JARVIS_EDGE_TTS_VOICE), SAPI5 as offline fallback."""
    if not text:
        return
    text = _say_user_name(text)
    try:
        asyncio.run(_speak_edge_async(text))
    except Exception as exc:  # noqa: BLE001
        print(f"[Speech] edge-tts failed ({type(exc).__name__}: {str(exc)[:120]}); using offline voice")
        _speak_sapi_fallback(text)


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
) -> str | None:
    """Blocking single-utterance capture using the local, offline Vosk engine.

    If on_partial is given, it's called with the live in-progress transcript
    (a str) as it firms up, so a caller can mirror it somewhere in real time.

    Returns the recognized text, or None if nothing intelligible was heard before timeout.
    Raises SpeechRecognitionError if the model or microphone isn't available.
    """
    model = _get_vosk_model()
    samplerate = config.VOSK_SAMPLE_RATE
    recognizer = vosk.KaldiRecognizer(model, samplerate)

    audio_queue: queue.Queue[bytes] = queue.Queue()

    def callback(indata, frames, time_info, status) -> None:  # noqa: ANN001
        audio_queue.put(bytes(indata))

    heard_speech = False
    last_voice_time = time.time()
    start_time = time.time()
    last_partial = ""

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

    with stream:
        while True:
            now = time.time()
            if now - start_time > timeout:
                break
            try:
                data = audio_queue.get(timeout=0.2)
            except queue.Empty:
                if heard_speech and time.time() - last_voice_time > silence_timeout:
                    break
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
                heard_speech = True
                last_voice_time = time.time()
            elif heard_speech and time.time() - last_voice_time > silence_timeout:
                break

    result = json.loads(recognizer.FinalResult())
    text = result.get("text", "").strip()
    return text or None
