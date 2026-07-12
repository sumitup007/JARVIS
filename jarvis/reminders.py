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
                if item["due_time"] <= now:
                    missed.append(item)
                else:
                    item.setdefault("id", uuid.uuid4().hex[:8])
                    self._reminders[item["id"]] = item
        if missed:
            self._save()  # drop the missed ones from disk right away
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
            due = [r for r in self._reminders.values() if r["due_time"] <= now]
            for item in due:
                del self._reminders[item["id"]]
        if not due:
            return
        self._save()
        for item in sorted(due, key=lambda r: r["due_time"]):
            self.announce.emit(f"Reminder: {item['message']}")

    # -- Thread-safe API for brain tools -------------------------------------

    def add_reminder(self, time_phrase: str, message: str) -> str:
        message = (message or "").strip()
        if not message:
            return "What should the reminder say?"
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
        lines = [
            f"{r['message']} (in {format_duration(r['due_time'] - now)}, at {_due_display(r['due_time'])})"
            for r in items
        ]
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
            }
            for r in items
        ]
