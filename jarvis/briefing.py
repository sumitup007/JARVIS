"""Spoken system report, daily briefing, and voice notes.

All public functions here are brain tools: they return short spoken-English
sentences (they're read aloud by TTS), they never raise, and they avoid
markdown, bullets, and non-ASCII symbols.

The GPU helper deliberately duplicates dashboard.py's _gpu_stats rather than
importing it — importing jarvis.dashboard drags in QtWebEngine, which is far
too heavy for a tool call.
"""

import subprocess
import time
from datetime import datetime

import psutil

from . import config, weather

READ_NOTES_LIMIT = 10
HEALTH_THRESHOLD_PCT = 90


# -- Spoken system report ----------------------------------------------------

def _gpu_stats() -> dict | None:
    """Lightweight duplicate of dashboard._gpu_stats (see module docstring)."""
    try:
        res = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=utilization.gpu,temperature.gpu,memory.used,memory.total",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=1,
            check=True,
        )
        parts = [p.strip() for p in res.stdout.strip().split(",")]
        if len(parts) == 4:
            return {
                "gpu_util": float(parts[0]),
                "gpu_temp": float(parts[1]),
                "gpu_mem_used": float(parts[2]),
                "gpu_mem_total": float(parts[3]),
            }
    except Exception:  # noqa: BLE001 — no NVIDIA GPU / no nvidia-smi is normal
        pass
    return None


def _uptime_phrase(seconds: float) -> str:
    minutes = max(0, int(seconds // 60))
    days, rem = divmod(minutes, 1440)
    hours, mins = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days} day{'s' if days != 1 else ''}")
    if hours:
        parts.append(f"{hours} hour{'s' if hours != 1 else ''}")
    if not days and (mins or not parts):
        parts.append(f"{mins} minute{'s' if mins != 1 else ''}")
    return " ".join(parts)


def get_system_report() -> str:
    """One flowing spoken paragraph: CPU, memory, C: disk, GPU (if any), uptime."""
    try:
        cpu = psutil.cpu_percent(interval=0.3)
        vm = psutil.virtual_memory()
        du = psutil.disk_usage("C:\\")
        gpu = _gpu_stats()
        uptime = _uptime_phrase(time.time() - psutil.boot_time())

        gb = 1024 ** 3
        clauses = [
            f"CPU is at {cpu:.0f} percent",
            f"memory at {vm.percent:.0f} percent using "
            f"{vm.used / gb:.0f} of {vm.total / gb:.0f} gigabytes",
            f"your C drive is {du.percent:.0f} percent full with "
            f"{du.free / gb:.0f} gigabytes free",
        ]
        if gpu is not None:
            clauses.append(
                f"GPU at {gpu['gpu_util']:.0f} percent and {gpu['gpu_temp']:.0f} degrees"
            )
        clauses.append(f"the system has been up for {uptime}")
        return ", ".join(clauses[:-1]) + ", and " + clauses[-1] + "."
    except Exception as exc:  # noqa: BLE001
        return f"I couldn't read the system stats: {exc}"


# -- Daily briefing -----------------------------------------------------------

def _greeting(hour: int) -> str:
    if hour < 12:
        return f"Good morning, {config.USER_NAME}."
    if hour < 17:
        return f"Good afternoon, {config.USER_NAME}."
    return f"Good evening, {config.USER_NAME}."


def _weather_sentence() -> str:
    try:
        data = weather.fetch_weather()
    except Exception:  # noqa: BLE001 — fetch_weather shouldn't raise, but be safe
        data = {"available": False}
    if not data.get("available"):
        return "I couldn't reach the weather service."
    sentence = f"It's {round(data['temp'])} degrees and {data['condition'].lower()}"
    city = data.get("city")
    if city and city != "Unknown":
        sentence += f" in {city}"
    return sentence + "."


def _health_clause() -> str:
    """One short clause: 'all systems are healthy' or what's above threshold."""
    try:
        issues = []
        if psutil.cpu_percent(interval=0.3) >= HEALTH_THRESHOLD_PCT:
            issues.append(f"CPU is above {HEALTH_THRESHOLD_PCT} percent")
        if psutil.virtual_memory().percent >= HEALTH_THRESHOLD_PCT:
            issues.append(f"memory is above {HEALTH_THRESHOLD_PCT} percent")
        if psutil.disk_usage("C:\\").percent >= HEALTH_THRESHOLD_PCT:
            issues.append(f"your C drive is above {HEALTH_THRESHOLD_PCT} percent full")
        if issues:
            return "Note: " + " and ".join(issues) + "."
        return "All systems are healthy."
    except Exception:  # noqa: BLE001
        return "I couldn't check system health."


def _reminders_sentence(reminder_store) -> str:
    """Pending-reminder summary; empty string when there's no store."""
    if reminder_store is None:
        return ""
    try:
        rows = reminder_store.dashboard_rows()
    except Exception:  # noqa: BLE001
        return "I couldn't check your reminders."
    if not rows:
        return "You have no pending reminders."
    count = len(rows)
    plural = "reminder" if count == 1 else "reminders"
    soonest = rows[0]
    display = soonest["due_display"]
    when = f"at {display}" if display[:1].isdigit() else display
    return f"You have {count} pending {plural}; the soonest is {soonest['message']}, due {when}."


def daily_briefing(reminder_store=None) -> str:
    """One spoken paragraph: greeting, time/date, weather, health, reminders."""
    try:
        now = datetime.now()
        time_str = now.strftime("%I:%M %p").lstrip("0")
        date_str = f"{now.strftime('%A, %B')} {now.day}, {now.year}"
        parts = [
            _greeting(now.hour),
            f"It's {time_str} on {date_str}.",
            _weather_sentence(),
            _health_clause(),
        ]
        reminders = _reminders_sentence(reminder_store)
        if reminders:
            parts.append(reminders)
        headline = _news_clause()
        if headline:
            parts.append(headline)
        return " ".join(parts)
    except Exception as exc:  # noqa: BLE001
        return f"I couldn't put your briefing together: {exc}"


def _news_clause() -> str:
    """One optional news line for the briefing; empty string when feeds fail."""
    try:
        from . import knowledge  # local import: keeps briefing usable without knowledge

        headline = knowledge.get_top_headline()
        return f"In the news: {headline}." if headline else ""
    except Exception:  # noqa: BLE001 — news must never break the briefing
        return ""


# -- Voice notes ----------------------------------------------------------------

def take_note(text: str) -> str:
    """Append a timestamped note line to the plain-text notes file."""
    try:
        text = " ".join(str(text or "").split())
        if not text:
            return "What should the note say?"
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        config.NOTES_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(config.NOTES_PATH, "a", encoding="utf-8") as fh:
            fh.write(f"[{stamp}] {text}\n")
        return f"Noted: {text}"
    except Exception as exc:  # noqa: BLE001
        return f"I couldn't save that note: {exc}"


def read_notes() -> str:
    """Speak the last few notes, most recent first."""
    try:
        try:
            with open(config.NOTES_PATH, encoding="utf-8") as fh:
                lines = [ln.strip() for ln in fh if ln.strip()]
        except FileNotFoundError:
            lines = []
        if not lines:
            return "You have no notes."
        count = len(lines)
        plural = "note" if count == 1 else "notes"
        recent = []
        for line in reversed(lines[-READ_NOTES_LIMIT:]):
            # Stored as "[2026-07-12 14:03] buy milk" — speak just the text.
            recent.append(line.split("] ", 1)[1] if "] " in line else line)
        return f"You have {count} {plural}. Most recent first: " + "; ".join(recent) + "."
    except Exception as exc:  # noqa: BLE001
        return f"I couldn't read your notes: {exc}"
