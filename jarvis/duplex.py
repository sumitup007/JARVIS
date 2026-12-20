"""Full-duplex voice: telling the user's voice apart from JARVIS's own.

The microphone stays open while JARVIS talks, so it also hears JARVIS through
the speakers, and a plain Windows mic has no echo canceller. The separation is
done on words instead: JARVIS knows exactly what it is saying, so whatever the
recognizer hears that isn't in that script (matched loosely, since the
recognizer mishears JARVIS too) is someone else talking.

With headphones there's no echo at all and any speech interrupts at once. With
speakers it takes an interrupt word ("stop", "wait", "jarvis") or a few
clearly foreign words, held for a moment, so JARVIS's own misheard words
don't make it stop itself. config.BARGE_IN turns interrupting off.
"""

import difflib
import json
import queue
import random
import re
import threading
import time

import numpy as np

from . import config

# -- Words, the way the recognizer writes them ---------------------------------

_ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen "
         "fourteen fifteen sixteen seventeen eighteen nineteen").split()
_TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()
_SYMBOLS = {"%": " percent ", "&": " and ", "+": " plus ", "°": " degrees ", "=": " equals ",
            "@": " at ", "$": " dollars ", "#": " number "}
_TOKEN = re.compile(r"[a-z]+(?:'[a-z]+)*|\d+")

# How TTS reads things the script writes differently.
_SPOKEN_AS = {
    "gb": ("gigabytes", "gigabyte", "gig", "gigs"), "mb": ("megabytes", "megabyte"),
    "tb": ("terabytes", "terabyte"), "kb": ("kilobytes", "kilobyte"), "ghz": ("gigahertz",),
    "mhz": ("megahertz",), "km": ("kilometers", "kilometres"), "mph": ("miles", "per", "hour"),
    "ok": ("okay",), "mr": ("mister",), "mrs": ("missus",), "dr": ("doctor",), "vs": ("versus",),
    "etc": ("et", "cetera"), "vram": ("ram",), "jarvis": ("jervis", "jarvis's"),
}
# Glue words TTS adds around numbers, units and lists.
_NUMBER_GLUE = {"point", "and", "oh", "hundred", "thousand", "million", "percent", "degrees",
                "dollars", "minus", "o'clock"}


def _number_words(n: int) -> list[str]:
    if n < 20:
        return [_ONES[n]]
    if n < 100:
        return [_TENS[n // 10]] + ([_ONES[n % 10]] if n % 10 else [])
    if n < 1000:
        return [_ONES[n // 100], "hundred"] + (_number_words(n % 100) if n % 100 else [])
    return _number_words(n // 1000) + ["thousand"] + (_number_words(n % 1000) if n % 1000 else [])


def _digits(token: str) -> list[str]:
    if len(token) > 6:  # phone numbers and the like are read digit by digit
        return [_ONES[int(d)] for d in token]
    return _number_words(int(token))


def words(text: str) -> list[str]:
    """Lower-case words with numbers spelled out, as Vosk transcribes speech
    ("It's 3:30 PM" -> it's three thirty pm)."""
    text = (text or "").lower().replace("’", "'")
    for symbol, word in _SYMBOLS.items():
        text = text.replace(symbol, word)
    out: list[str] = []
    for token in _TOKEN.findall(text):
        out.extend(_digits(token) if token.isdigit() else [token])
    return out


# Too common, or too often misheard, to tell anyone's voice apart.
FILLER_WORDS = frozenset(
    "a an the and or but so of to in on at it is i uh um huh hmm mm oh ah er eh".split())


def _meaningful(word: str) -> bool:
    return len(word) > 1 and word not in FILLER_WORDS


# -- Interruptions -------------------------------------------------------------

STOP_WORDS = frozenset("stop quiet enough cancel silence shush shut".split())
INTERRUPT_WORDS = STOP_WORDS | frozenset("wait hold pause jarvis hey excuse".split())
# Leading phrases that only mean "stop talking" / "listen to me".
_LEAD_PHRASES = sorted([
    ("stop", "talking"), ("shut", "up"), ("be", "quiet"), ("hold", "on"), ("hang", "on"),
    ("wait", "a", "second"), ("wait", "a", "sec"), ("wait", "a", "minute"), ("one", "second"),
    ("excuse", "me"), ("hey", "jarvis"), ("ok", "jarvis"), ("okay", "jarvis"),
    ("stop",), ("wait",), ("hold",), ("pause",), ("quiet",), ("enough",), ("cancel",),
    ("silence",), ("shush",), ("jarvis",), ("hey",),
], key=len, reverse=True)
_STOP_LEADS = {("stop", "talking"), ("shut", "up"), ("be", "quiet"), ("stop",), ("quiet",),
               ("enough",), ("cancel",), ("silence",), ("shush",), ("pause",)}
# Said last, these mean "stop talking", whatever stray words came before.
_STOP_ENDINGS = sorted([("stop",), ("stop", "talking"), ("shut", "up"), ("be", "quiet"),
                        ("quiet",), ("enough",), ("silence",), ("shush",)], key=len, reverse=True)
_QUESTION_WORDS = {"how", "why", "what", "what's", "when", "where", "who", "which"}
# Politeness around an interruption ("okay stop", "stop please") — not a request.
_SOFT_WORDS = FILLER_WORDS | {"ok", "okay", "please", "sir", "just", "now", "alright", "right", "it"}
# "stop the music", "cancel my timer", "pause this": the verb is the request.
_OBJECT_STARTS = {"the", "my", "this", "that", "these", "those", "all", "it", "everything",
                  "playing", "music", "song", "video", "timer", "timers", "reminder", "reminders",
                  "screen", "agent", "download", "downloads", "recording"}
PAUSE_SEC = 0.2  # a gap after "stop" that makes it "Stop. <new request>"


def _entries(heard) -> list[dict]:
    """Words as Vosk result entries ({word, start, end, conf}); plain strings
    get no timings and full confidence. A whole sentence (one str) is split
    into its words, not read letter by letter."""
    if isinstance(heard, str):
        heard = words(heard)
    out = []
    for item in heard:
        if isinstance(item, dict):
            out += [{**item, "word": w} for w in words(item.get("word", ""))]
        else:
            out.append({"word": item, "conf": 1.0})
    return out


def _lead_at(entries: list[dict], i: int) -> tuple | None:
    """The interrupt lead-in ("wait", "hey jarvis", "stop.") at position i, if any."""
    ws = [e["word"] for e in entries]
    for phrase in _LEAD_PHRASES:
        k = len(phrase)
        if tuple(ws[i:i + k]) != phrase:
            continue
        if phrase in _STOP_LEADS and i + k < len(ws):
            last, after = entries[i + k - 1], entries[i + k]
            if last.get("end") is not None and after.get("start") is not None:
                if after["start"] - last["end"] < PAUSE_SEC:
                    return None  # "stop the music" in one go: that's the request
            elif after["word"] in _OBJECT_STARTS:
                return None
        return phrase
    return None


def parse_interruption(heard) -> tuple[str, str]:
    """What talking over JARVIS meant: ("command", text) to answer, ("stop", "")
    for "stop" / "be quiet" (and end the conversation), or ("listen", "") for
    "wait" / "jarvis" (stop talking and listen). `heard` is words, or Vosk
    result entries with timings (better: "Stop. What's…" vs "stop the music")."""
    entries = _entries(heard)
    core = [e["word"] for e in entries if e["word"] not in _SOFT_WORDS]
    for phrase in _STOP_ENDINGS:
        k, before = len(phrase), core[:-len(phrase)]
        if tuple(core[-k:]) == phrase and len(before) <= 2 and not _QUESTION_WORDS & set(before):
            return "stop", ""  # "stop", "jarvis stop talking", "can you be quiet"

    i, stop = 0, False
    while i < len(entries):
        if entries[i]["word"] in _SOFT_WORDS:
            i += 1
            continue
        phrase = _lead_at(entries, i)
        if phrase is None:
            break
        stop = stop or phrase in _STOP_LEADS
        i += len(phrase)
    rest = [e["word"] for e in entries[i:]]
    if any(_meaningful(w) and w not in _SOFT_WORDS for w in rest):
        return "command", " ".join(rest)
    return ("stop" if stop else "listen"), ""


# -- Echo filter ---------------------------------------------------------------

ECHO_SIMILARITY = 0.75  # SequenceMatcher ratio for a long word to count as JARVIS's
FOREIGN_RUN = 3         # foreign words among the last 5 that mean "the user is talking"
FOREIGN_RUN_LONG = 2    # ...of which at least this many have 4+ letters
ALIGN_AHEAD = 8         # script words ahead of the last one placed that JARVIS may have reached...
TTS_WORDS_PER_SEC = 3.5  # ...plus this many per second since (generous: edge-tts says ~2.5)


class EchoFilter:
    """Tells whether heard words are part of what JARVIS is saying (`script`)."""

    def __init__(self, script: str) -> None:
        self.script = words(script)
        self._known = set(self.script) | _NUMBER_GLUE
        for word in self.script:
            self._known.update(_SPOKEN_AS.get(word, ()))
        self._long = [w for w in self._known if len(w) >= 4]
        self._cache: dict[str, bool] = {}

    def is_echo_word(self, word: str) -> bool:
        if word in self._known:
            return True
        if len(word) < 4:
            return False  # short words must match exactly: too many near-misses
        hit = self._cache.get(word)
        if hit is None:
            hit = any(difflib.SequenceMatcher(None, word, known).ratio() >= ECHO_SIMILARITY
                      for known in self._long)
            self._cache[word] = hit
        return hit

    def foreign(self, heard: list[str]) -> list[str]:
        return [w for w in heard if _meaningful(w) and not self.is_echo_word(w)]

    def interrupted_by(self, heard: list[str]) -> str | None:
        """Why `heard` (the current utterance) means the user is talking over
        JARVIS — an interrupt word, or "speech" — or None."""
        meaningful = [w for w in heard if _meaningful(w)]
        for word in meaningful:
            if word in INTERRUPT_WORDS and not self.is_echo_word(word):
                return word
        tail = [w for w in meaningful[-5:] if not self.is_echo_word(w)]
        if len(tail) >= FOREIGN_RUN and sum(len(w) >= 4 for w in tail) >= FOREIGN_RUN_LONG:
            return "speech"
        return None

    def user_part(self, heard: list[str]) -> list[str]:
        """`heard` from where the user started talking (drops the JARVIS words
        the recognizer heard before that)."""
        positions = [i for i, w in enumerate(heard) if _meaningful(w)]
        for n, i in enumerate(positions):
            word = heard[i]
            if self.is_echo_word(word):
                continue
            window = positions[n:n + 4]
            if word in INTERRUPT_WORDS or sum(not self.is_echo_word(heard[j]) for j in window) >= min(2, len(window)):
                return heard[i:]
        return []


    def user_start(self, timed: list[dict]) -> float | None:
        """When the user started talking, from the utterance heard so far
        (Vosk words with times): walk back from the newest word through the
        user's words (JARVIS's own words between them are fine) until two of
        JARVIS's words in a row. None if the newest words aren't the user's."""
        start, echo_run = None, 0
        for entry in reversed(timed):
            word = entry.get("word", "")
            if not _meaningful(word):
                continue
            if self.is_echo_word(word):
                echo_run += 1
                if echo_run >= 2:
                    break
            else:
                echo_run = 0
                start = entry.get("start")
        return start

    def _same(self, heard: str, scripted: str) -> bool:
        """Could `heard` be the recognizer's version of the script word `scripted`?"""
        if heard == scripted or heard in _SPOKEN_AS.get(scripted, ()):
            return True
        if len(heard) >= 3 and len(scripted) > len(heard) and heard in scripted:
            return True  # heard in pieces: "day" for "today", "cast" for "forecast"
        return len(heard) >= 4 and difflib.SequenceMatcher(None, heard, scripted).ratio() >= ECHO_SIMILARITY

    def jarvis_entries(self, timed: list[dict], until: float | None = None) -> set[int]:
        """Which of the heard words (Vosk entries, in time order) are JARVIS's
        own: words matching its script in order, about where it has got to.
        A user repeating one of its words is out of sequence, so stays the
        user's. Nothing heard from `until` on is JARVIS's (it had stopped)."""
        mine, pos, last_t = set(), -1, 0.0
        for i, entry in enumerate(timed):
            word, t = entry["word"], entry.get("start")
            if not _meaningful(word) or (until is not None and t is not None and t >= until):
                continue
            ahead = ALIGN_AHEAD + (int(TTS_WORDS_PER_SEC * max(0.0, t - last_t)) if t is not None else 0)
            for j in range(pos + 1, min(len(self.script), pos + 1 + ahead)):
                if self._same(word, self.script[j]):
                    mine.add(i)
                    pos, last_t = j, (t if t is not None else last_t)
                    break
        return mine


def is_echo(text: str, script: str) -> bool:
    """True if a transcript is just JARVIS's own voice (`script`) — e.g. the
    tail of its reply, heard as the mic reopened. Short answers are never
    treated as echo, even when they repeat its words ("Spotify", "yes")."""
    heard = [w for w in words(text) if _meaningful(w)]
    if len(heard) < 3 or not script:
        return False
    echo = EchoFilter(script)
    return sum(echo.is_echo_word(w) for w in heard) / len(heard) >= 0.8


# -- Wake word and dismissals --------------------------------------------------

def _wake_token() -> str:
    tokens = words(config.WAKE_WORD) or ["jarvis"]
    return tokens[-1]


def _is_wake_token(word: str, token: str) -> bool:
    return word == token or (len(word) >= 5 and difflib.SequenceMatcher(None, word, token).ratio() >= 0.66)


def after_wake_word(text: str) -> str | None:
    """What followed the wake word in `text` ("hey jarvis what time is it" ->
    "what time is it", "" if nothing); None if the wake word isn't in it."""
    heard, token = words(text), _wake_token()
    for i, word in enumerate(heard):
        if _is_wake_token(word, token):
            return " ".join(heard[i + 1:])
    return None


def strip_wake_word(text: str) -> str:
    """Drop a leading "hey jarvis" said out of habit mid-conversation."""
    heard, token = words(text), _wake_token()
    for i, word in enumerate(heard[:3]):
        if _is_wake_token(word, token):
            return " ".join(heard[i + 1:])
    return text


_DISMISSALS = {
    "that's all", "that is all", "that's it", "that is it", "that will be all", "that'll be all",
    "nothing", "nothing else", "never mind", "nevermind", "no thanks", "no thank you", "thanks",
    "thank you", "stop listening", "go to standby", "standby", "goodbye", "good bye", "bye",
    "bye bye", "dismissed", "we're done", "we are done", "i'm done", "i am done", "all done",
    "that's all thanks", "that's all thank you", "thanks that's all", "thank you that's all",
}
_POLITE = {"jarvis", "sir", "please", "ok", "okay", "alright", "hey", "great", "cool", "perfect"}


def is_dismissal(text: str) -> bool:
    """True for "that's all", "thanks", "never mind"… — ends a conversation."""
    heard = [w for w in words(text) if w not in _POLITE]
    return " ".join(heard) in _DISMISSALS


def dismissal_reply() -> str:
    title = random.choice(config.USER_TITLES or ["sir"])
    return random.choice([f"Very good, {title}.", f"Anytime, {title}.", f"As you wish, {title}.",
                          f"I'll be here, {title}.", "Standing by."])


# -- Watching the mic while JARVIS speaks --------------------------------------

MAX_COMMAND_SEC = 15.0  # an interrupting sentence is cut off after this long
ECHO_LAG_SEC = 0.6       # JARVIS's voice still reaching the mic after it's told to stop
MIN_OVERLAP_CONF = 0.7   # words heard over JARVIS's voice below this are usually garbled
_user_over_until = 0.0  # time.monotonic() until which the HUD shows "you" over JARVIS


def user_talking_over() -> bool:
    """True while someone other than JARVIS is being heard as it speaks."""
    return time.monotonic() < _user_over_until


def _clear_enough(heard: list[dict], overlap_end: float) -> bool:
    """Can a request heard over JARVIS's voice be trusted? Yes if the user
    kept talking once JARVIS had stopped; if it was all said over JARVIS,
    only when it came through clearly (overlapping voices garble words)."""
    if any(e.get("start", 0.0) >= overlap_end for e in heard):
        return True
    meaningful = [e for e in heard if _meaningful(e["word"])]
    return len(meaningful) >= 3 and sum(e.get("conf", 1.0) for e in meaningful) / len(meaningful) >= 0.9


def _level(block: bytes) -> float:
    samples = np.frombuffer(block, dtype=np.int16)
    return float(np.abs(samples).mean()) if samples.size else 0.0


class BargeInMonitor:
    """Transcribes the microphone (on its own thread) while JARVIS speaks.

    `interrupted` is set the moment the user is clearly talking over JARVIS:
    pass it to speech.speak(stop=...) and playback stops there. `result()`
    then waits for the user to finish their sentence and says what it meant
    (see parse_interruption). Use as a context manager around speaking."""

    def __init__(self, ear, script: str) -> None:
        self.interrupted = threading.Event()
        self.echo = EchoFilter(script)
        self._ear = ear
        self._queue: queue.Queue | None = None
        self._closed = threading.Event()
        self._finished = threading.Event()
        self._result: tuple[str, str] = ("listen", "")
        self._thread = threading.Thread(target=self._run, daemon=True, name="barge-in")

    def __enter__(self) -> "BargeInMonitor":
        self._queue = self._ear.tap()
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._closed.set()
        self._thread.join(timeout=3)
        self._ear.untap(self._queue)

    def result(self, timeout: float = MAX_COMMAND_SEC + 5) -> tuple[str, str]:
        self._finished.wait(timeout)
        return self._result

    def _next_block(self) -> bytes | None:
        try:
            return self._queue.get(timeout=0.1)
        except queue.Empty:
            return None

    def _run(self) -> None:
        global _user_over_until
        try:
            import vosk

            from .speech import _get_vosk_model
            rec = vosk.KaldiRecognizer(_get_vosk_model(), config.VOSK_SAMPLE_RATE)
            rec.SetWords(True)         # word start times (seconds since this
            rec.SetPartialWords(True)  # recognizer's first block), to cut at the user
        except Exception as exc:  # noqa: BLE001 — no barge-in, speaking still works
            print(f"[Duplex] can't watch the mic while speaking: {exc}")
            self._finished.set()
            return

        # 1. Until the user talks over JARVIS (or JARVIS finishes).
        last_reason, done = None, []  # done: finished utterances, as timed words
        earlier: list[dict] = []      # utterances before the interruption (JARVIS's)
        fed = 0  # samples given to the recognizer: its clock for word times
        while not self._closed.is_set():
            block = self._next_block()
            if block is None:
                continue
            fed += len(block) // 2
            final = rec.AcceptWaveform(block)
            if final:
                timed = json.loads(rec.Result()).get("result", [])
            else:
                timed = json.loads(rec.PartialResult()).get("partial_result", [])
            utterance = [w for entry in timed for w in words(entry.get("word", ""))]
            if final:
                earlier += timed
            if self.echo.foreign(utterance):
                _user_over_until = time.monotonic() + 0.8
            reason = self.echo.interrupted_by(utterance)
            # Must hold for two updates (or a finished utterance): the
            # recognizer's first guess at JARVIS's own voice is often wrong.
            if reason is not None and (final or reason == last_reason):
                print(f"[Duplex] interrupted ({reason}): {' '.join(utterance)!r}")
                self.interrupted.set()
                cut_at = fed / config.VOSK_SAMPLE_RATE  # JARVIS stops talking about now
                user_from = self.echo.user_start(timed)
                if final:
                    earlier = earlier[:len(earlier) - len(timed)]
                    done.append(timed)
                break
            last_reason = None if final else reason
        else:
            self._finished.set()
            return  # JARVIS finished speaking uninterrupted

        # 2. Let the user finish their sentence (JARVIS has stopped talking).
        started = last_voice = time.monotonic()
        while not self._closed.is_set():
            block = self._next_block()
            now = time.monotonic()
            if block is not None:
                if _level(block) > config.VOSK_VOICE_THRESHOLD:
                    last_voice = now
                    _user_over_until = now + 0.8
                if rec.AcceptWaveform(block):
                    done.append(json.loads(rec.Result()).get("result", []))
            if now - last_voice > config.VOSK_SILENCE_TIMEOUT_SEC or now - started > MAX_COMMAND_SEC:
                break
        done.append(json.loads(rec.FinalResult()).get("result", []))
        overlap_end = cut_at + ECHO_LAG_SEC
        history = _entries(earlier)
        timed = _entries([entry for part in done for entry in part])
        mine = {i - len(history) for i in self.echo.jarvis_entries(history + timed, until=overlap_end)}
        heard = []
        for i, entry in enumerate(timed):
            t = entry.get("start", 0.0)
            if i in mine or (user_from is not None and t < user_from - 0.05):
                continue  # JARVIS's own words, or from before the user started
            if t < overlap_end and entry.get("conf", 1.0) < MIN_OVERLAP_CONF:
                continue  # garbled by the overlap
            heard.append(entry)
        if user_from is None:
            kept = self.echo.user_part([e["word"] for e in heard])
            heard = heard[len(heard) - len(kept):] if kept else []
        kind, text = parse_interruption(heard)
        if kind == "command" and not _clear_enough(heard, overlap_end):
            kind, text = "listen", ""  # stop and let them say it again, rather than guess
        self._result = (kind, text)
        print(f"[Duplex] you said: {' '.join(e['word'] for e in heard)!r} -> {self._result}")
        self._finished.set()
