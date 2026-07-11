"""Speech I/O: offline Vosk for speech-to-text.

Text-to-speech prefers a natural-sounding edge-tts neural voice and falls
back to the local SAPI5 voice if there's no internet or edge-tts fails.
"""

import asyncio
import ctypes
import json
import os
import queue
import tempfile
import time

import numpy as np
import pyttsx3
import sounddevice as sd
import vosk

from . import config

vosk.SetLogLevel(-1)

_tts_engine = None
_vosk_model = None


def _get_tts_engine():
    global _tts_engine
    if _tts_engine is None:
        _tts_engine = pyttsx3.init()
        _tts_engine.setProperty("rate", config.TTS_RATE)
        if config.TTS_VOICE_HINT:
            for voice in _tts_engine.getProperty("voices"):
                if config.TTS_VOICE_HINT in voice.name.lower():
                    _tts_engine.setProperty("voice", voice.id)
                    break
    return _tts_engine


def _speak_sapi_fallback(text: str) -> None:
    engine = _get_tts_engine()
    engine.say(text)
    engine.runAndWait()


def _play_mp3(path: str) -> None:
    winmm = ctypes.windll.winmm
    alias = "jarvis_tts"
    winmm.mciSendStringW(f'open "{path}" type mpegvideo alias {alias}', None, 0, None)
    winmm.mciSendStringW(f"play {alias} wait", None, 0, None)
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


def speak(text: str) -> None:
    """Blocking text-to-speech: French-accented edge-tts voice, SAPI5 as offline fallback."""
    if not text:
        return
    try:
        asyncio.run(_speak_edge_async(text))
    except Exception:  # noqa: BLE001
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
