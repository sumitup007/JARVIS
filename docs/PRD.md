# JARVIS — PRD: Next Three Features

**Product:** JARVIS desktop voice assistant (Windows 10, Python 3.14, PyQt6)
**Owner:** Product / single hobbyist user
**Status:** Approved for build
**Date:** 2026-07-10

## Background

JARVIS already listens (Vosk STT, wake word, double-clap), speaks (edge-tts),
thinks (Gemini/Claude/OpenAI/Ollama with tool-use), controls a browser
(Playwright), and renders a full HUD dashboard. What it *cannot* do yet is act
on the PC itself, remember anything across restarts, or manage time on the
user's behalf. These three gaps are the highest-leverage fixes: each is buildable
in a few hours on the existing stack with no new heavy dependencies or API keys.

**Selected features:** (1) Voice system control — P0, (2) Voice timers &
reminders — P1, (3) Persistent memory — P2.
**Considered and deferred:** global hotkey (low wow, trivially added later),
daily briefing (becomes a thin composition of weather + telemetry + the P1
reminder store once P1 ships — build it after).

---

## P0 — Voice System Control

*"Jarvis, open Spotify… volume up… pause… lock my screen."* The signature
Iron-Man moment, and the most-used feature every single day. Implemented as
new brain tools backed by `ctypes`/`pywin32` (already installed) — no new deps.

### User stories

- As the user, I say "open notepad" / "close spotify" and the app launches or exits without me touching the keyboard.
- As the user, I say "volume 30 percent", "mute", or "pause the music" and system volume/media playback responds immediately.
- As the user, I say "lock the screen" when I walk away, and Windows locks.

### Acceptance criteria

1. New tools registered in `ALL_TOOLS` (`brain.py`): `open_app`, `close_app`, `set_volume`, `media_control` (play_pause/next/previous), `lock_screen`; all four cloud/local backends can invoke them through the existing `_run_tool` dispatch.
2. "Open <app>" resolves at minimum: apps on PATH, Start-Menu shortcuts, and a small built-in alias map (notepad, calculator, browser, spotify, explorer); unresolvable names return a spoken "I couldn't find <app>" rather than an exception.
3. "Set volume to N percent", "mute/unmute", and relative "volume up/down" all work via WinAPI (waveOut/IAudioEndpointVolume or `keybd_event` volume keys); result is audible within 1 second.
4. `media_control` sends media virtual-key events (VK_MEDIA_PLAY_PAUSE, VK_MEDIA_NEXT_TRACK, VK_MEDIA_PREV_TRACK) and affects the foreground media player (verified with Spotify and a browser YouTube tab).
5. `close_app` terminates by process name with graceful WM_CLOSE first, force-kill only on explicit "force close"; never kills `python`/JARVIS itself (denylist).

### Out of scope

- Window management (move/resize/snap), multi-monitor control, keyboard/mouse macros, launching apps with arguments, UWP deep app enumeration, "type this for me" dictation into other apps.

### Touches

- **New:** `jarvis/system_control.py` (all WinAPI/psutil logic).
- **Modified:** `jarvis/brain.py` (tool schemas + `_run_tool` cases, one system-prompt sentence).

---

## P1 — Voice Timers, Alarms & Reminders

*"Remind me in 20 minutes to take the pizza out."* Turns JARVIS from a toy into
a daily utility, and shows off the full loop: voice in → scheduled → spoken
announcement out, with a live dashboard card.

### User stories

- As the user, I say "remind me in 20 minutes to stretch" and JARVIS speaks the reminder aloud at the right time, even if I've done other things since.
- As the user, I say "set a timer for 5 minutes" and get a spoken "your 5 minute timer is done" plus a visible countdown on the dashboard.
- As the user, I ask "what reminders do I have?" or say "cancel the pizza reminder" and JARVIS answers/acts correctly.

### Acceptance criteria

1. New brain tools `set_reminder(delay_or_time, message)`, `list_reminders`, `cancel_reminder`; relative ("in 20 minutes", "in 2 hours") and simple absolute ("at 6:30 pm") times both parse; ambiguous input yields a spoken clarifying question, not a silent failure.
2. Firing a reminder speaks the message via the existing TTS path and pulses the orb, and works even when no conversation turn is active (scheduled on a QTimer in the Qt event loop, announced through the same speak pipeline `conversation_worker` uses, queued if a turn is in progress).
3. Dashboard Home tab shows a "Reminders & Timers" card listing pending items with live countdowns, updating on the existing `_push_update` tick; fired/cancelled items disappear.
4. Pending reminders persist to a JSON file and are restored on restart; reminders whose time passed while JARVIS was off are announced once as "missed" on startup.
5. Cancelling by fuzzy description ("cancel the pizza one") removes exactly one matching item and confirms verbally.

### Out of scope

- Recurring schedules ("every day at 9"), calendar/ICS integration, snooze, Windows toast notifications, cross-device sync.

### Touches

- **New:** `jarvis/reminders.py` (store + QTimer scheduling + JSON persistence).
- **Modified:** `jarvis/brain.py` (tools), `jarvis/main.py` (wire announcements into the speak/turn queue), `jarvis/dashboard.py` (card data in `_push_update`, HUD card markup/JS).

---

## P2 — Persistent Memory

*"Remember that my server's IP is 192.168.1.42."* Conversation history and a
fact store survive restarts, so JARVIS stops greeting the user like a stranger
every launch. Quietly the biggest quality multiplier for every other feature.

### User stories

- As the user, I say "remember that I prefer dark roast" and weeks later JARVIS uses that fact unprompted when relevant.
- As the user, I restart JARVIS and can say "what were we talking about yesterday?" and get a correct answer.
- As the user, I say "forget what I told you about the server" and the fact is gone, verifiably ("what do you remember?").

### Acceptance criteria

1. Each turn (user text + assistant reply, timestamp, backend) is appended to a local JSONL/SQLite log; on startup the last N turns (config-capped, default ~20) are rehydrated into the active backend's message history so context carries over `Brain.reset()`/restart.
2. New tools `remember_fact(fact)`, `forget_fact(query)`, `list_memories`; stored facts are injected into the system prompt on every request across **all** backends (Gemini, Claude, OpenAI, Ollama).
3. Memory survives restart: store a fact, quit, relaunch, ask about it — correct answer with no cloud storage involved (plain local file under the project or `%LOCALAPPDATA%`).
4. Fact store is capped (default 50 facts) with a spoken warning when full; the injected memory block is size-bounded so it cannot blow the context window on small Ollama models.
5. Saying "wipe your memory" (or deleting the file) fully resets both history and facts, confirmed verbally.

### Out of scope

- Vector/semantic retrieval or embeddings, automatic fact extraction from ordinary chat (facts are stored only on explicit "remember..."), memory editing UI on the dashboard, multi-user profiles.

### Touches

- **New:** `jarvis/memory.py` (history log + fact store + prompt-block builder).
- **Modified:** `jarvis/brain.py` (tools, system-prompt injection, history rehydration in `__init__`/`reset`), `jarvis/config.py` (paths + caps).

---

## Release note (draft)

**JARVIS now runs your PC, your clock, and never forgets.** This release gives
JARVIS real hands and a real memory: ask it to open or close apps, set the
volume, skip tracks, or lock your screen — all by voice, fully offline-capable.
Say "remind me in 20 minutes to..." and JARVIS speaks up right on time, with
pending timers and reminders counting down live on the dashboard, surviving
restarts. And with persistent memory, JARVIS finally remembers: conversations
carry over between sessions, and anything you tell it to "remember" is woven
into every future chat on every brain backend — stored locally, wiped on
command.
