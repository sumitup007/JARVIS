"""Voice reminders & timers: store + scheduling + JSON persistence.

Design notes
------------
- ReminderStore is a QObject created on (and living on) the MAIN Qt thread.
- Scheduling uses a single 1-second "sweep" QTimer rather than one QTimer per
  reminder: every second the sweep (running on the main thread) checks the
  mutex-guarded reminder dict for anything due and fires it. This keeps the
  worker-thread API trivially thread-safe — brain tools running on
  ConversationWorker/TextCommandWorker threads only touch plain data under a
  threading.Lock and never have to marshal QTimer creation across threads.
  Worst-case firing latency is <1s, which is far below what a spoken reminder
  needs.
- Reminders persist as JSON (config.REMINDERS_PATH). Items whose due time
  passed while JARVIS was off are announced once as "missed" shortly after
  startup (delayed a few seconds so main.py has connected `announce` and the
  audio path is up), then dropped from the store.
"""

import json
import re
import threading
import time
import uuid
from datetime import datetime, timedelta

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from . import config

SWEEP_INTERVAL_MS = 1000
MISSED_ANNOUNCE_DELAY_MS = 4000

CLARIFY_REPLY = (
    "I couldn't work out when you want that. When should I remind you — "
    "for example 'in 20 minutes' or 'at 6:30 pm'?"
)

_NUMBER_WORDS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
    "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
    "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20,
    "thirty": 30, "forty": 40, "forty-five": 45, "fortyfive": 45, "fifty": 50,
    "sixty": 60, "ninety": 90, "half": 0.5,
}

_UNIT_SECONDS = {
    "second": 1, "seconds": 1, "sec": 1, "secs": 1, "s": 1,
    "minute": 60, "minutes": 60, "min": 60, "mins": 60, "m": 60,
    "hour": 3600, "hours": 3600, "hr": 3600, "hrs": 3600, "h": 3600,
    "day": 86400, "days": 86400,
}

_AMOUNT = r"(\d+(?:\.\d+)?|" + "|".join(sorted(_NUMBER_WORDS, key=len, reverse=True)) + r")"
_UNIT = r"(" + "|".join(sorted(_UNIT_SECONDS, key=len, reverse=True)) + r")"
_RELATIVE_PAIR_RE = re.compile(rf"\b{_AMOUNT}\s*{_UNIT}\b")
# A candidate clock time only counts if it has "at/by", ":minutes", or am/pm —
# otherwise a bare number like the "20" in "in 20 minutes" would match.
_CLOCK_RE = re.compile(
    r"(?:\b(at|by)\s+)?\b(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)?\b", re.IGNORECASE
)

_REWRITES = (
    ("an hour and a half", "90 minutes"),
    ("one and a half hours", "90 minutes"),
    ("half an hour", "30 minutes"),
    ("a minute and a half", "90 seconds"),
    ("a couple of", "2"),
    ("a couple", "2"),
)

# -- Recurrence ("every day at 9 am", "every monday at 6 pm") -----------------
# The reminder dict gains an optional "repeat" field:
#   None                                                  -> one-shot (legacy)
#   {"kind": "daily"|"weekly"|"weekdays",
#    "time": "HH:MM", "weekday": 0-6 or None}             -> recurring
# Absence of the key keeps old one-shot reminders (and old reminders.json
# files) working unchanged.
_WEEKDAY_NAMES = [
    "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday",
]
_WEEKDAYS = {
    "monday": 0, "mon": 0,
    "tuesday": 1, "tues": 1, "tue": 1,
    "wednesday": 2, "wed": 2,
    "thursday": 3, "thurs": 3, "thur": 3, "thu": 3,
    "friday": 4, "fri": 4,
    "saturday": 5, "sat": 5,
    "sunday": 6, "sun": 6,
}
_RECURRENCE_TRIGGER_RE = re.compile(r"\b(everyday|every|each|daily|weekly)\b", re.IGNORECASE)
_WEEKDAY_RE = re.compile(
    r"\b(" + "|".join(sorted(_WEEKDAYS, key=len, reverse=True)) + r")s?\b", re.IGNORECASE
)


def _extract_clock(text: str) -> tuple[int, int] | None:
    """Pull the first real clock time ("9 am", "07:30", "at 6 pm") from `text`.

    A bare number (no "at/by", no ":MM", no am/pm) does not count, so
    "every 20 minutes" doesn't get mistaken for 8:20-style clock times.
    Returns (hour_24, minute) or None.
    """
    for clock in _CLOCK_RE.finditer(text):
        has_at, minute_str, meridiem_raw = clock.group(1), clock.group(3), clock.group(4)
        if not (has_at or minute_str or meridiem_raw):
            continue
        hour = int(clock.group(2))
        minute = int(minute_str or 0)
        meridiem = (meridiem_raw or "").replace(".", "").lower()
        if minute > 59:
            return None
        if meridiem:
            if not 1 <= hour <= 12:
                return None
            if meridiem == "pm" and hour != 12:
                hour += 12
            elif meridiem == "am" and hour == 12:
                hour = 0
        elif not 0 <= hour <= 23:
            return None
        return hour, minute
    return None


def _valid_repeat(repeat) -> bool:
    """True when `repeat` is a well-formed recurrence spec (defensive on load)."""
    if not isinstance(repeat, dict):
        return False
    if repeat.get("kind") not in ("daily", "weekly", "weekdays"):
        return False
    time_str = repeat.get("time")
    if not isinstance(time_str, str) or not re.fullmatch(r"\d{1,2}:\d{2}", time_str):
        return False
    hh, mm = (int(p) for p in time_str.split(":"))
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return False
    if repeat["kind"] == "weekly" and repeat.get("weekday") not in range(7):
        return False
    return True


def _next_occurrence(repeat: dict, after: float) -> float:
    """First epoch strictly after `after` that matches the recurrence spec."""
    hh, mm = (int(p) for p in repeat["time"].split(":"))
    candidate = datetime.fromtimestamp(after).replace(
        hour=hh, minute=mm, second=0, microsecond=0
    )
    kind = repeat["kind"]
    for _ in range(8):  # bounded: at most a week ahead + the strict-after step
        ok = candidate.timestamp() > after
        if kind == "weekdays":
            ok = ok and candidate.weekday() < 5
        elif kind == "weekly":
            ok = ok and candidate.weekday() == repeat["weekday"]
        if ok:
            return candidate.timestamp()
        candidate += timedelta(days=1)
    return candidate.timestamp()


def _time_display(time_str: str) -> str:
    hh, mm = (int(p) for p in time_str.split(":"))
    return datetime(2000, 1, 1, hh, mm).strftime("%I:%M %p").lstrip("0")


def _recurrence_display(repeat: dict) -> str:
    """Human phrasing: 'every day at 9:00 AM', 'every Monday at 6:00 PM'."""
    at = _time_display(repeat["time"])
    kind = repeat["kind"]
    if kind == "weekdays":
        return f"every weekday at {at}"
    if kind == "weekly":
        return f"every {_WEEKDAY_NAMES[repeat['weekday']]} at {at}"
    return f"every day at {at}"


def parse_recurrence(phrase: str, now: float | None = None):
    """Parse a recurring phrase into (repeat_spec, first_due_epoch).

    Recognises "every day/each day/daily at <time>", "every <weekday> at
    <time>", and "every weekday at <time>". Returns None when the phrase isn't
    a recognised recurrence (so callers fall back to the one-shot parser) or
    when it looks recurring but has no parseable clock time (so the tool can
    ask a clarifying question).
    """
    if not phrase or not phrase.strip():
        return None
    now = time.time() if now is None else now
    text = phrase.strip().lower()
    for old, new in _REWRITES:
        text = text.replace(old, new)
    if not _RECURRENCE_TRIGGER_RE.search(text):
        return None
    clock = _extract_clock(text)
    if clock is None:
        return None
    hour, minute = clock
    time_str = f"{hour:02d}:{minute:02d}"

    weekday_match = _WEEKDAY_RE.search(text)
    if weekday_match:
        spec = {
            "kind": "weekly",
            "time": time_str,
            "weekday": _WEEKDAYS[weekday_match.group(1).lower()],
        }
    elif re.search(r"\bweek\s?day", text) or "work day" in text or "workday" in text:
        spec = {"kind": "weekdays", "time": time_str, "weekday": None}
    else:
        spec = {"kind": "daily", "time": time_str, "weekday": None}
    return spec, _next_occurrence(spec, now)


def _amount_value(token: str) -> float | None:
    token = token.lower()
    if token in _NUMBER_WORDS:
        return float(_NUMBER_WORDS[token])
    try:
        return float(token)
    except ValueError:
        return None


def parse_time_phrase(phrase: str, now: float | None = None) -> float | None:
    """Parse a spoken time phrase into an absolute epoch timestamp.

    Handles relative phrases ("in 20 minutes", "2 hours", "90 seconds",
    "one minute", "an hour and a half" -> summed value/unit pairs) and simple
    absolute today/tomorrow clock times ("at 6:30 pm", "at 18:30",
    "tomorrow at 7 am"). Returns None when nothing parseable is found.
    """
    if not phrase or not phrase.strip():
        return None
    now = time.time() if now is None else now
    text = phrase.strip().lower()
    for old, new in _REWRITES:
        text = text.replace(old, new)

    # Absolute clock time ("at 6:30 pm", "at 18:30", "6 pm"), optionally "tomorrow".
    for clock in _CLOCK_RE.finditer(text):
        has_at, minute_str, meridiem_raw = clock.group(1), clock.group(3), clock.group(4)
        if not (has_at or minute_str or meridiem_raw):
            continue  # bare number, e.g. the "20" in "in 20 minutes"

        hour = int(clock.group(2))
        minute = int(minute_str or 0)
        meridiem = (meridiem_raw or "").replace(".", "").lower()
        if minute > 59:
            return None
        if meridiem:
            if not 1 <= hour <= 12:
                return None
            if meridiem == "pm" and hour != 12:
                hour += 12
            elif meridiem == "am" and hour == 12:
                hour = 0
        elif not 0 <= hour <= 23:
            return None

        base = datetime.fromtimestamp(now)
        due = base.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if "tomorrow" in text:
            due += timedelta(days=1)
        elif due.timestamp() <= now:
            # "at 6:30" when it's already 8pm means tomorrow morning.
            due += timedelta(days=1)
        return due.timestamp()

    # Relative duration: sum every "<amount> <unit>" pair found
    # ("in 1 hour 30 minutes" -> 5400s).
    total = 0.0
    for amount_token, unit_token in _RELATIVE_PAIR_RE.findall(text):
        amount = _amount_value(amount_token)
        if amount is None:
            continue
        total += amount * _UNIT_SECONDS[unit_token]
    if total > 0:
        return now + total

    return None


def format_duration(seconds: float) -> str:
    """Human phrasing for confirmations: '5 minutes', '1 hour 30 minutes'."""
    seconds = max(0, int(round(seconds)))
    if seconds < 60:
        return f"{seconds} second{'s' if seconds != 1 else ''}"
    minutes, secs = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    parts = []
    if hours:
        parts.append(f"{hours} hour{'s' if hours != 1 else ''}")
    if minutes:
        parts.append(f"{minutes} minute{'s' if minutes != 1 else ''}")
    if not hours and secs and minutes < 5:
        parts.append(f"{secs} second{'s' if secs != 1 else ''}")
    return " ".join(parts) or "0 seconds"


def _due_display(due_time: float) -> str:
    due = datetime.fromtimestamp(due_time)
    day = ""
    today = datetime.now().date()
    if due.date() == today + timedelta(days=1):
        day = "tomorrow "
    elif due.date() != today:
        day = due.strftime("%b %d ")
    return day + due.strftime("%I:%M %p").lstrip("0")


class ReminderStore(QObject):
    """Pending reminders/timers. Create on the main thread.

    Worker threads (brain tools) may call add_reminder / list_reminders /
    cancel_reminder / dashboard_rows directly: they only read/write the
    lock-guarded dict and write the JSON file. Firing happens on the main
    thread via the 1s sweep QTimer, which emits `announce`.
    """

    announce = pyqtSignal(str)

    def __init__(self, path=None, parent=None) -> None:
        super().__init__(parent)
        self._path = path if path is not None else config.REMINDERS_PATH
        self._lock = threading.Lock()
        self._save_lock = threading.Lock()  # serializes file writes across threads
        self._reminders: dict[str, dict] = {}  # id -> {id, message, due_time, created_at}

        missed = self._load()
        if missed:
            QTimer.singleShot(MISSED_ANNOUNCE_DELAY_MS, lambda: self._announce_missed(missed))

        self._sweep_timer = QTimer(self)
        self._sweep_timer.timeout.connect(self._sweep)
        self._sweep_timer.start(SWEEP_INTERVAL_MS)

    # -- Persistence (call sites hold no assumptions about thread) ----------

    def _load(self) -> list[dict]:
        """Load the JSON file; returns items that came due while JARVIS was off.

        A corrupt or wrong-shape file (hand-edited, torn write) must never crash
        startup — anything unusable is skipped or treated as an empty store.
        """
        try:
            with open(self._path, encoding="utf-8") as fh:
                items = json.load(fh).get("reminders", [])
            if not isinstance(items, list):
                return []
        except Exception:  # noqa: BLE001 — a bad file must not take down startup
            return []

        now = time.time()
        missed: list[dict] = []
        with self._lock:
            for item in items:
                if not isinstance(item, dict) or "message" not in item:
                    continue
                if not isinstance(item.get("due_time"), (int, float)):
                    continue
                # Drop a malformed recurrence rather than choke on it — the
                # reminder then behaves as a one-shot.
                if item.get("repeat") is not None and not _valid_repeat(item["repeat"]):
                    item.pop("repeat", None)
                if item["due_time"] <= now:
                    missed.append(item)
                    repeat = item.get("repeat")
                    if repeat is not None:
                        # Recurring: announce ONE missed occurrence, then roll
                        # forward to the next future one (never spam N days).
                        item.setdefault("id", uuid.uuid4().hex[:8])
                        item["due_time"] = _next_occurrence(repeat, now)
                        self._reminders[item["id"]] = item
                    # A one-shot missed item is announced once and dropped.
                else:
                    item.setdefault("id", uuid.uuid4().hex[:8])
                    self._reminders[item["id"]] = item
        if missed:
            self._save()  # persist the rolled-forward / dropped items right away
        return missed

    def _save(self) -> None:
        """Write current state to disk. Call WITHOUT holding the lock."""
        with self._lock:
            items = sorted(self._reminders.values(), key=lambda r: r["due_time"])
        # Serialize writers: add/cancel run on worker threads while _sweep saves
        # from the main thread — concurrent writes to the same tmp path corrupt
        # the store (or PermissionError on Windows).
        with self._save_lock:
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self._path.with_suffix(".json.tmp")
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump({"reminders": items}, fh, indent=2)
                tmp.replace(self._path)
            except OSError as exc:
                print(f"[Reminders] Couldn't save {self._path}: {exc}")

    # -- Firing (main thread only) ------------------------------------------

    def _announce_missed(self, missed: list[dict]) -> None:
        for item in missed:
            self.announce.emit(f"Missed reminder from while I was offline: {item['message']}")

    def _sweep(self) -> None:
        now = time.time()
        with self._lock:
            due = sorted(
                (r for r in self._reminders.values() if r["due_time"] <= now),
                key=lambda r: r["due_time"],
            )
            # Snapshot fire order/messages BEFORE mutating due_time on recurring
            # ones (rescheduling would otherwise reshuffle the sort).
            announcements = [item["message"] for item in due]
            for item in due:
                repeat = item.get("repeat")
                if repeat is not None:
                    # Recurring: reschedule the next occurrence instead of
                    # deleting, so it fires again next day/week/weekday.
                    item["due_time"] = _next_occurrence(repeat, now)
                else:
                    del self._reminders[item["id"]]
        if not due:
            return
        self._save()
        for message in announcements:
            self.announce.emit(f"Reminder: {message}")

    # -- Thread-safe API for brain tools -------------------------------------

    def add_reminder(self, time_phrase: str, message: str) -> str:
        message = (message or "").strip()
        if not message:
            return "What should the reminder say?"

        # Try recurring first ("every day at 9 am"); fall back to a one-shot.
        recurrence = parse_recurrence(time_phrase or "")
        if recurrence is not None:
            repeat, due_time = recurrence
            item = {
                "id": uuid.uuid4().hex[:8],
                "message": message,
                "due_time": due_time,
                "created_at": time.time(),
                "repeat": repeat,
            }
            with self._lock:
                self._reminders[item["id"]] = item
            self._save()
            return (
                f"Reminder set — I'll remind you to {message} "
                f"{_recurrence_display(repeat)}."
            )

        due_time = parse_time_phrase(time_phrase or "")
        if due_time is None:
            return CLARIFY_REPLY

        item = {
            "id": uuid.uuid4().hex[:8],
            "message": message,
            "due_time": due_time,
            "created_at": time.time(),
        }
        with self._lock:
            self._reminders[item["id"]] = item
        self._save()

        delta = due_time - time.time()
        if delta < 12 * 3600:
            when = f"in {format_duration(delta)}"
        else:
            when = f"at {_due_display(due_time)}"
        return f"Reminder set — I'll remind you to {message} {when}."

    def list_reminders(self) -> str:
        with self._lock:
            items = sorted(self._reminders.values(), key=lambda r: r["due_time"])
        if not items:
            return "You have no reminders or timers set."
        now = time.time()
        lines = []
        for r in items:
            repeat = r.get("repeat")
            if repeat is not None:
                lines.append(
                    f"{r['message']}, {_recurrence_display(repeat)} "
                    f"(next {_due_display(r['due_time'])})"
                )
            else:
                lines.append(
                    f"{r['message']} (in {format_duration(r['due_time'] - now)}, "
                    f"at {_due_display(r['due_time'])})"
                )
        count = len(items)
        plural = "reminder" if count == 1 else "reminders"
        return f"You have {count} {plural}: " + "; ".join(lines)

    def cancel_reminder(self, query: str) -> str:
        query = (query or "").strip().lower()
        if not query:
            return "Which reminder should I cancel?"
        with self._lock:
            matches = [r for r in self._reminders.values() if query in r["message"].lower()]
            if len(matches) == 1:
                del self._reminders[matches[0]["id"]]
        if not matches:
            return f"I couldn't find a reminder matching '{query}'."
        if len(matches) > 1:
            listing = "; ".join(m["message"] for m in sorted(matches, key=lambda r: r["due_time"]))
            return f"I found {len(matches)} matching reminders: {listing}. Which one should I cancel?"
        self._save()
        return f"Cancelled the reminder: {matches[0]['message']}."

    # -- Dashboard ------------------------------------------------------------

    def dashboard_rows(self) -> list[dict]:
        now = time.time()
        with self._lock:
            items = sorted(self._reminders.values(), key=lambda r: r["due_time"])
        return [
            {
                "message": r["message"],
                "due_in_seconds": max(0, int(r["due_time"] - now)),
                "due_display": _due_display(r["due_time"]),
                # Empty string for one-shots; recurrence phrase for recurring
                # ones so the dashboard can show a "recurring" badge/label.
                "recurrence": (
                    _recurrence_display(r["repeat"]) if r.get("repeat") is not None else ""
                ),
            }
            for r in items
        ]
