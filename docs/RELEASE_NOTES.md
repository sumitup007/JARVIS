# JARVIS Release Notes

Versioning: `MAJOR.MINOR.PATCH`, and every release carries a codename. Each
entry lists **New features** and **Bug fixes** separately. Newest first. The
running version lives in `jarvis/version.py` and is shown in the dashboard's
notifications center; each release is also a git tag (`v0.2.0`, ...).

---

## v0.2.1 — "Picture Perfect" (2026-07-12)

The HUD, in pictures — and every local model you own, configured automatically.

![The JARVIS HUD dashboard](img/dashboard.png)

### New features

1. **Pictures in the release notes** — this page now renders as rich text with
   real screenshots (the "What's new" view in the notifications center renders
   markdown, images included).
2. **All local models auto-configured** — every model installed in Ollama is
   discovered at startup and becomes a switchable backend button; nothing to
   list by hand (`JARVIS_LOCAL_MODELS` now only pins an order/subset if you
   want one). Pull a new model, restart JARVIS, and it's there.
3. **The orb's wardrobe** — for the curious, its four states:

![Orb states: idle, listening, thinking, speaking](img/orb-states.png)

### Bug fixes

- The notifications dropdown could be painted over by the cards below it
  (every card creates its own stacking layer); the top bar now stacks above
  them and the panel got an opaque background so nothing bleeds through:

![Notifications dropdown over the telemetry card](img/notifications.png)

- Local-model discovery tolerates Ollama's slow first-request warm-up after
  login instead of silently falling back to a hardcoded model list.

---

## v0.2.0 — "Hands, Clock & Memory" (2026-07-12)

JARVIS now runs your PC, your clock, and never forgets. Built by a full agent
team — product owner, five developers, a code reviewer, and QA (76 checks
passing) — on top of the v0.1.0 core.

### New features

1. **Switchable AI brains** — Gemini, Claude, and OpenAI in the cloud, plus
   four local models (llama3.2:3b, llama3.2:1b, qwen2.5:1.5b, gemma3:4b), each
   its own one-click button on the dashboard. No silent fallback: the brain you
   pick is the brain that answers.
2. **Benchmarked on your hardware** — all four local models measured on this
   PC's GPU (48-118 tokens/sec; see docs/BENCHMARKS.md for the table and
   per-model guidance).
3. **Open and close apps by voice** — "open spotify", "close notepad";
   Start-Menu aware, with a protected-process denylist.
4. **Volume, media, and lock** — "volume 30 percent", "mute", "next track",
   "lock my screen" — real Windows audio interface with graceful key fallback.
5. **Timers, alarms and reminders** — "remind me in 20 minutes to stretch";
   spoken right on time (even mid-conversation they queue politely), live
   countdown card on the dashboard, and they survive restarts — anything missed
   while JARVIS was off is announced once on startup.
6. **Persistent conversation memory** — chats carry over between launches;
   ask "what were we talking about yesterday?" and get a real answer.
7. **"Remember that..." fact store** — facts you tell JARVIS are woven into
   every future conversation on every brain, stored locally, wiped on command.
8. **Global hotkeys** — Ctrl+Alt+J to talk, Ctrl+Alt+D for the dashboard,
   from anywhere in Windows.
9. **Sleep mode** — "go to sleep" makes JARVIS ignore claps and clicks until
   you say "hey jarvis" (or press the hotkey). Privacy on demand.
10. **Voice screenshots** — "take a screenshot" saves a timestamped PNG to
    Pictures\JARVIS.
11. **Clipboard awareness** — "what's on my clipboard?" / "summarize my
    clipboard".
12. **Spoken system report** — "how's my system doing?" reads CPU, memory,
    disk, GPU and uptime aloud.
13. **Daily briefing** — "give me my briefing": greeting, time and date, real
    local weather, system health, and your pending reminders in one breath.
14. **Voice notes** — "take a note: buy milk" / "read my notes",
    timestamped to a local file.
15. **Notifications center** — the bell in the dashboard top bar collects
    release news, fired reminders, and errors, with an unread badge and this
    very page behind the "What's new" entry.

### Bug fixes

- Startup no longer crashes on a corrupt/hand-edited reminders file, a typo'd
  default backend, or an empty local-model list (falls back gracefully).
- Reminder file writes are serialized across threads (previously torn
  concurrent writes could corrupt the store).
- Reminders that fired during a typed dashboard command could be delayed
  indefinitely — they now speak as soon as the command finishes.
- The microphone could resume mid-announcement and hear JARVIS's own voice
  (self-triggering the wake word); resume now waits for speech to finish.
- Backend switch buttons re-rendered every second and could swallow clicks;
  they now only re-render on change with delegated click handling.
- Volume-key fallback no longer claims a mute state it cannot verify.

### Known notes

- The Ollama desktop app must be running for local models (it starts on login
  by default).
- gemma3:4b has slow prompt ingestion on 8 GB GPUs — best for one-off
  questions, not long chats.

---

## v0.1.0 — "First Light" (2026-07-08)

The original core: a talking, listening, browsing JARVIS with a HUD.

### New features

- Floating orb overlay with state colors (idle/listening/thinking/speaking/
  error), draggable, hidden while idle or when the dashboard is open.
- Voice loop: offline Vosk speech-to-text with live transcription into the
  dashboard command line, natural edge-tts voice with offline SAPI5 fallback.
- Three activation paths: "hey jarvis" wake word, double clap, click.
- Wake-word greetings, auto follow-up listening when JARVIS asks a question.
- Full-screen HUD dashboard (PyQt6 + QWebEngineView): clock, weather,
  CPU/memory/GPU/network telemetry, top processes, recent projects with git
  status, AI token usage, directives, scratchpad, focus timer, tabs.
- Browser control by voice via Playwright (open/search/navigate/click/fill/
  read pages, tab management).
- Typed command console wired to the same brain as voice.

### Bug fixes

- Closing the dashboard no longer quits the whole app.
- Persistent red error state until the next successful reply, with the reason
  shown on the dashboard.
- Gemini "thinking" mode claimed actions without calling tools — disabled for
  tool reliability.
- AVG antivirus TLS interception broke all Python HTTPS (fixed via
  pip-system-certs).
- PyQt 6.11/Python 3.14 native crash in the orb's radial gradient paint.
