"""Always-listening / full-duplex voice tests (duplex.py, voice_activation.py,
conversation_worker.py).

The word-level checks run anywhere. The audio checks synthesize speech with
the offline Windows SAPI voices (nothing is played aloud, the real microphone
is never opened) and run it through the real Vosk model: JARVIS's reply in one
voice stands in for its echo from the speakers, and the user talking over it
in another — so they're skipped where SAPI or the Vosk model isn't available.

    python tests/test_duplex.py      or      pytest tests/
"""
import os, sys, tempfile, threading, time, wave
from pathlib import Path
from unittest import mock

REPO = str(Path(__file__).resolve().parents[1])
sys.path.insert(0, REPO)
os.environ.setdefault("JARVIS_HISTORY_LOG_PATH", f"{tempfile.mkdtemp()}/h.jsonl")

import numpy as np

from jarvis import config, duplex

fails = []
def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond: fails.append(name)

W = duplex.words

# -- 1. words as the recognizer writes them -----------------------------------
check("numbers and symbols spelled out",
      W("It's 3:30 PM, 72° and 45% humid") == ["it's", "three", "thirty", "pm", "seventy", "two",
                                               "degrees", "and", "forty", "five", "percent", "humid"])
check("long digit strings read digit by digit", W("call 5551234") == ["call", "five", "five", "five", "one", "two", "three", "four"])

# -- 2. echo filter -------------------------------------------------------------
script = "The weather in Sunnyvale is 72 degrees and sunny, sir. Shall I open Spotify?"
echo = duplex.EchoFilter(script)
check("script words are echo", all(echo.is_echo_word(w) for w in ["weather", "sunnyvale", "seventy", "spotify"]))
check("misheard script words are echo", echo.is_echo_word("whether") and echo.is_echo_word("sunnyvail"))
check("other words are not", not echo.is_echo_word("london") and not echo.is_echo_word("tomorrow"))
check("echo with mishearings doesn't interrupt",
      echo.interrupted_by(W("the whether in sunny veil is seventy two degrees")) is None)
check("'stop' interrupts", echo.interrupted_by(W("the weather in stop")) == "stop")
check("a foreign sentence interrupts", echo.interrupted_by(W("what about tomorrow in london")) == "speech")
check("two foreign words aren't enough", echo.interrupted_by(W("sunny london tomorrow")) is None)
check("'stop' JARVIS is saying itself isn't an interruption",
      duplex.EchoFilter("I'll stop the music.").interrupted_by(["stop"]) is None)
check("user part skips JARVIS's words",
      echo.user_part(W("the weather in sunnyvale wait what about london")) == W("wait what about london"))

# -- 3. what an interruption meant ---------------------------------------------------
P = duplex.parse_interruption
check("stop", P(["stop"]) == ("stop", "") and P(W("shut up")) == ("stop", "") and P(W("okay stop talking")) == ("stop", ""))
check("wait / jarvis = listen", P(["wait"]) == ("listen", "") and P(W("hey jarvis")) == ("listen", ""))
check("lead-in stripped from a command", P(W("hold on what time is it")) == ("command", "what time is it"))
check("stop then a command is a command", P(W("stop what's the weather tomorrow")) == ("command", "what's the weather tomorrow"))
check("'no' is kept (it's meaning)", P(W("no i meant tomorrow")) == ("command", "no i meant tomorrow"))
check("nothing heard = listen", P([]) == ("listen", ""))
check("a whole sentence works too (not read letter by letter)",
      P("stop") == ("stop", "") and P("actually what about tomorrow") == ("command", "actually what about tomorrow"))
check("'stop the music' is a request, not a lead-in", P(W("stop the music")) == ("command", "stop the music"))
check("stray words before 'stop talking' (garbled overlap)", P(W("can jarvis stop talking")) == ("stop", ""))
check("a question ending in 'stop' is a request", P(W("how do i stop")) == ("command", "how do i stop"))
def timed(*spec):  # (word, start, end)
    return [{"word": w, "start": a, "end": b, "conf": 1.0} for w, a, b in spec]
check("'Stop. What's…' (pause after stop) drops the stop",
      P(timed(("stop", 0, .3), ("what's", .8, 1), ("the", 1, 1.1), ("time", 1.1, 1.4))) == ("command", "what's the time"))
check("'stop playing' said in one go keeps the verb",
      P(timed(("stop", 0, .3), ("playing", .35, .7))) == ("command", "stop playing"))

# -- 4. JARVIS hearing itself after it stops talking -----------------------------------
check("echo tail recognized", duplex.is_echo("shall i open spotify sir", "Shall I open Spotify, sir?"))
check("one-word answer that repeats JARVIS isn't echo", not duplex.is_echo("spotify", "Shall I open Spotify, sir?"))
check("an answer with new words isn't echo", not duplex.is_echo("open spotify please", "Shall I open Spotify, sir?"))

# -- 5. wake word / dismissals ----------------------------------------------------------
check("request after the wake word", duplex.after_wake_word("hey jarvis what time is it") == "what time is it")
check("misheard wake word", duplex.after_wake_word("hey travis open youtube") == "open youtube")
check("wake word alone", duplex.after_wake_word("hey jarvis") == "")
check("no wake word", duplex.after_wake_word("what time is it") is None)
check("habitual 'hey jarvis' stripped", duplex.strip_wake_word("hey jarvis what's up") == "what's up")
check("'jarvis' later in a sentence kept", duplex.strip_wake_word("tell me about jarvis") == "tell me about jarvis")
check("dismissals", all(duplex.is_dismissal(t) for t in ["that's all", "thanks jarvis", "no thank you sir", "never mind"]))
check("not dismissals", not any(duplex.is_dismissal(t) for t in ["thanks what about tomorrow", "nothing is working"]))
replies = [duplex.dismissal_reply() for _ in range(50)]
check("dismissal reply uses a title", all(any(t in r for t in config.USER_TITLES + ["Standing"]) for r in replies))


# -- 6. conversation flow (speech mocked) ------------------------------------------------
from jarvis import conversation_worker as cw, speech

class FakeBrain:
    last_backend = "gemini"
    def __init__(self): self.asked = []
    def ask(self, text):
        self.asked.append(text)
        return f"Answer to {text}."

class FakeEar:
    running = True
    voice_active = False
    def tap(self): return None
    def untap(self, q): pass

def run_worker(heard, interrupt_at=None, **kw):
    """Run a ConversationWorker synchronously: `heard` is what listen_once
    returns each time; reply number `interrupt_at` is talked over."""
    brain, spoken, states = FakeBrain(), [], []
    heard = list(heard)
    class Monitor:
        def __init__(self, ear, script): self.interrupted = threading.Event(); self.n = len(spoken)
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def result(self, timeout=None): return kw.pop("interruption")
    def speak(text, stop=None):
        spoken.append(text)
        if stop is not None and interrupt_at is not None and len([s for s in spoken if s.startswith("Answer")]) == interrupt_at:
            stop.set(); return False
        return True
    w = cw.ConversationWorker(brain, kw.pop("source", "click"), ear=FakeEar(), first_text=kw.pop("first_text", None))
    w.state_changed.connect(states.append)
    with mock.patch.object(speech, "listen_once", side_effect=lambda **a: heard.pop(0) if heard else None), \
         mock.patch.object(speech, "speak", side_effect=speak), \
         mock.patch.object(cw.duplex, "BargeInMonitor", Monitor):
        w.run()
    return brain, spoken, states

with mock.patch.object(cw.config, "ALWAYS_LISTEN", True), mock.patch.object(cw.config, "BARGE_IN", True):
    brain, spoken, states = run_worker(["what time is it", "and the weather", None])
    check("conversation keeps listening without the wake word", brain.asked == ["what time is it", "and the weather"])
    check("states: listening, thinking, speaking, back to idle", states[0] == "listening" and "thinking" in states and states[-1] == "idle")
    brain, spoken, states = run_worker(["what time is it", "that's all, thanks"])
    check("'that's all' ends it with a short reply", brain.asked == ["what time is it"] and len(spoken) == 2 and not spoken[-1].startswith("Answer"))
    brain, spoken, states = run_worker(["tell me a long story", None], interrupt_at=1,
                                       interruption=("command", "what's the weather instead"))
    check("talking over JARVIS asks the new question", brain.asked == ["tell me a long story", "what's the weather instead"] and "hearing" in states)
    brain, spoken, states = run_worker(["tell me a long story", "more"], interrupt_at=1, interruption=("stop", ""))
    check("'stop' over JARVIS ends the conversation", brain.asked == ["tell me a long story"])
    brain, spoken, states = run_worker(["tell me a long story", "what's the time", None], interrupt_at=1,
                                       interruption=("listen", ""))
    check("'wait' over JARVIS: it says 'go ahead' and listens",
          brain.asked == ["tell me a long story", "what's the time"] and spoken[1] in cw.WAKE_WORD_GREETINGS)
    brain, spoken, states = run_worker(["hey jarvis what's up", None])
    check("habitual wake word stripped from requests", brain.asked == ["what's up"])
    brain, spoken, states = run_worker([None], source="open_mic", first_text="turn up the volume")
    check("open-mic request answered without listening first", brain.asked == ["turn up the volume"])
with mock.patch.object(cw.config, "ALWAYS_LISTEN", False):
    brain, spoken, states = run_worker(["what time is it", "and the weather"])
    check("ALWAYS_LISTEN off: one request per activation", brain.asked == ["what time is it"])


# -- 7. real audio: SAPI voices through the real Vosk model --------------------------------
def sapi_audio(text, voice_hint):
    """`text` spoken by a SAPI voice, as 16 kHz mono int16 (never played)."""
    import pyttsx3
    engine = pyttsx3.init()
    for v in engine.getProperty("voices"):
        if voice_hint in v.name.lower():
            engine.setProperty("voice", v.id)
            break
    engine.setProperty("rate", 175)
    path = os.path.join(tempfile.mkdtemp(), "x.wav")
    engine.save_to_file(text, path)
    engine.runAndWait()
    with wave.open(path) as w:
        rate, data = w.getframerate(), np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
        if w.getnchannels() == 2:
            data = data[::2]
    t = np.arange(0, len(data) / rate, 1 / 16000)
    return np.interp(t, np.arange(len(data)) / rate, data.astype(np.float32))

def blocks(signal, size=2000):
    pcm = np.clip(signal, -32768, 32767).astype(np.int16).tobytes()
    return [pcm[i:i + size * 2] for i in range(0, len(pcm), size * 2)]

class AudioEar:
    """Stands in for the microphone, in real time: JARVIS's voice (the echo)
    plus the user's, starting `offset` seconds in. Like the real speaker
    output, JARVIS's voice stops as soon as it's interrupted."""
    running = True
    def __init__(self, echo, user=None, offset=0.0):
        n = max(len(echo), int(offset * 16000) + (len(user) if user is not None else 0)) + 16000 * 2
        self.echo, self.user = np.zeros(n, np.float32), np.zeros(n, np.float32)
        self.echo[:len(echo)] = echo
        if user is not None:
            self.user[int(offset * 16000):int(offset * 16000) + len(user)] = user
        self.stopped = threading.Event()
        self.done = threading.Event()
    def tap(self):
        import queue
        q = queue.Queue()
        def feed():
            for i in range(0, len(self.echo), 2000):
                chunk = self.user[i:i + 2000] + (0 if self.stopped.is_set() else self.echo[i:i + 2000])
                q.put(np.clip(chunk, -32768, 32767).astype(np.int16).tobytes())
                time.sleep(0.125)
            self.done.set()
        threading.Thread(target=feed, daemon=True).start()
        return q
    def untap(self, q): pass

def monitor_on(echo, script, user=None, offset=0.0):
    ear = AudioEar(echo, user, offset)
    with duplex.BargeInMonitor(ear, script) as m:
        while not ear.done.is_set() and not m.interrupted.is_set():
            time.sleep(0.02)
        if m.interrupted.is_set():
            ear.stopped.set()  # speech.speak(stop=...) ends playback here
            return True, m.result(timeout=40)
        return False, None

try:
    speech._get_vosk_model()
    jarvis_line = ("Certainly, sir. The forecast for Sunnyvale shows clear skies today, with a high of "
                   "seventy two degrees and a light breeze from the west this afternoon.")
    # The user sits nearer the mic than the speakers: JARVIS's echo at ~-9 dB.
    echo_audio = sapi_audio(jarvis_line, "zira") * 0.35
    have_audio = True
except Exception as exc:  # noqa: BLE001
    print(f"SKIP real-audio checks: {exc}")
    have_audio = False

if have_audio:
    silence = np.zeros(16000 * 2, dtype=np.float32)
    hit, _ = monitor_on(echo_audio, jarvis_line)
    check("JARVIS's own voice alone never interrupts it", not hit)
    shop_line = ("I have opened YouTube for you, master. The top result is a cooking video about "
                 "stuffed peppers, and the shop link is in the description.")
    hit, _ = monitor_on(sapi_audio(shop_line, "zira") * 0.35, shop_line)
    check("...not even when it says words like 'stop' ('top', 'stuffed', 'shop')", not hit)

    hit, result = monitor_on(echo_audio * 0, jarvis_line, sapi_audio("Stop.", "david"), 2.0)
    check("headphones (no echo): 'stop' stops it", hit and result == ("stop", ""))
    print(f"      heard: {result}")

    hit, result = monitor_on(echo_audio, jarvis_line, sapi_audio("Stop. What is the time in London?", "david"), 2.0)
    check("user talking over JARVIS interrupts it", hit)
    check("...and their request is heard without JARVIS's words",
          result is not None and result[0] == "command" and "london" in result[1]
          and not any(w in result[1] for w in ("forecast", "today", "day", "with", "breeze", "afternoon")))
    print(f"      heard: {result}")

    hit, result = monitor_on(echo_audio, jarvis_line, sapi_audio("Wait, what about the weather in London tomorrow?", "david"), 1.5)
    check("a request reusing JARVIS's words is still heard",
          hit and result[0] == "command" and "london" in result[1] and "tomorrow" in result[1])
    print(f"      heard: {result}")

    hit, result = monitor_on(echo_audio, jarvis_line, sapi_audio("Jarvis, stop talking.", "david"), 2.5)
    check("'stop talking' said over JARVIS: it stops, and doesn't act on garbled words",
          hit and result[0] in ("stop", "listen"))
    print(f"      heard: {result}")

    # One breath: "hey jarvis, what time is it" -> the request is in the wake audio.
    from jarvis import voice_activation
    wake_line = sapi_audio("Hey Jarvis, what time is it?", "david")
    ear = voice_activation.VoiceActivationListener()
    if ear._wake_recognizer is None:
        print("SKIP wake word check: no wake recognizer")
    else:
        fired = []
        ear.activation_requested.connect(fired.append)
        ear._stream = object()  # pretend the mic is open; feed audio by hand
        ear._detecting, ear._reset_pending, ear._ignore_until = True, True, 0
        q = ear.tap()
        for b in blocks(np.concatenate([np.zeros(8000), wake_line, silence])):
            ear._on_audio(b, None, None, None)
            now, data = ear._detect_queue.get_nowait()
            ear._check_wake_word(data)
        audio = ear.take_wake_audio()
        request = duplex.after_wake_word(speech.transcribe(audio)) if audio else None
        check("wake word detected", fired == ["wake_word"])
        check("request said in the same breath is recovered", request is not None and "time" in request)
        print(f"      request: {request!r}")
        check("tap got every block", q.qsize() > 10)
        check("level meter moved", ear.level >= 0 and ear._last_voice > 0)


# -- 8. the always-open mic's detection thread (fed by hand, no real mic) ------------------
from PyQt6.QtCore import QCoreApplication
from jarvis import voice_activation
qapp = QCoreApplication.instance() or QCoreApplication([])

def wait_for(cond, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end and not cond():
        qapp.processEvents()
        time.sleep(0.01)
    return cond()

with mock.patch.object(voice_activation.config, "WAKE_WORD", ""):  # claps only: quick
    ear = voice_activation.VoiceActivationListener()
fired = []
ear.activation_requested.connect(fired.append)  # delivered across threads, like in the app
ear._stream = object()  # pretend the mic is open
ear._detector = threading.Thread(target=ear._detect_loop, daemon=True)
ear._detector.start()
ear.resume()
time.sleep(voice_activation.RESUME_GUARD_SEC + 0.05)
rng = np.random.default_rng(0)
clap = (rng.standard_normal(2000) * 12000).astype(np.int16).tobytes()
quiet = np.zeros(2000, np.int16).tobytes()
for block in [clap, quiet, quiet, quiet, clap]:
    ear._on_audio(block, None, None, None)
    time.sleep(0.125)
check("double clap detected on the detection thread", wait_for(lambda: fired == ["clap"]))
loud_now = ear.voice_active and ear.level > 0.5  # the last block was the clap
ear._on_audio(quiet, None, None, None)
time.sleep(voice_activation.VOICE_HOLD_SEC + 0.05)
check("level meter and voice activity follow the mic", loud_now and not ear.voice_active and ear.level == 0.0)
ear.suspend()
fired.clear()
for block in [clap, quiet, quiet, quiet, clap]:
    ear._on_audio(block, None, None, None)
    time.sleep(0.125)
check("suspended (in a conversation): claps ignored", not wait_for(lambda: fired, 1.0))
q = ear.tap()
ear._on_audio(quiet, None, None, None)
check("...but the stream still reaches listeners", q.qsize() == 1)
ear.untap(q)
ear.resume()
for block in [clap, quiet, quiet, quiet, clap]:  # within the resume guard: ignored
    ear._on_audio(block, None, None, None)
check("just after resuming, JARVIS's own last word can't trigger it", not wait_for(lambda: fired, 0.8))


def test_duplex():
    assert not fails, fails


if __name__ == "__main__":
    print(f"\n{len(fails)} failed" if fails else "\nall passed")
    sys.exit(1 if fails else 0)
