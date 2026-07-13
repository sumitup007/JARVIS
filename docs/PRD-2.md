# JARVIS — PRD-2: v0.3.0 Feature Set

**Product:** JARVIS desktop voice assistant (Windows 10, Python 3.14, PyQt6)
**Owner:** Product / single hobbyist user · **Status:** Approved for build · **Date:** 2026-07-12
**Baseline:** v0.2.1 "Picture Perfect" — voice loop (wake word/clap/hotkey/click/console), 8 auto-discovered backends, browser & PC control, one-shot reminders, persistent memory, screenshots/clipboard, sleep mode, system report, daily briefing, voice notes, current-conditions weather, full HUD with notifications center.
**Constraints for every feature:** no new pip packages, no paid/keyed APIs, hours-not-days on the existing stack.

Ten features, four workstreams. Numbering is stable IDs, not priority order.

---

## F1 — Recurring reminders
**Pitch:** "Every day at 9 am, take your pills" — reminders that come back, extending the one-shot store in `reminders.py`.

**User stories**
- As the user, I say "remind me every day at 9 am to take my pills" and it fires daily at 9:00 without re-asking.
- As the user, "what reminders do I have?" distinguishes recurring ones ("daily at 9:00 AM") and "cancel my pills reminder" stops all future occurrences.

**Acceptance criteria**
1. `parse_time_phrase`/`add_reminder` accept "every day/morning/evening at <time>", "every <weekday> at <time>", and "every N hours/minutes"; unsupported phrases fall back to the existing one-shot behavior with the current spoken confirmation.
2. After a recurring reminder fires, the next occurrence is computed, persisted, and shown on the dashboard countdown card; it survives a restart (next occurrence, not the stale past one, is scheduled).
3. Missed-while-off recovery announces at most ONE missed occurrence per recurring reminder on startup, then schedules the next future one.
4. `list_reminders` and `cancel_reminder` (brain tools unchanged in schema) correctly describe and cancel recurring entries; the JSON store remains loadable by v0.2.1 code shape (additive `recurrence` field only).

**Out of scope:** calendar/ICS integration, cron-style expressions, per-occurrence snooze, editing a recurrence in place (cancel + recreate instead).
**Files touched:** `jarvis/reminders.py` (parse + store + scheduling), `jarvis/brain.py` (tool description text only), `jarvis/web/dashboard.html` (recurring badge on the Reminders card).

## F2 — System tray icon
**Pitch:** JARVIS lives in the Windows tray — Talk / Dashboard / Sleep / Quit menu, and a presence even when the dashboard is closed (today the app has no taskbar footprint at all while idle).

**User stories**
- As the user, with the dashboard closed and the orb hidden, I can see JARVIS is running and left-click the tray icon to open the dashboard.
- As the user, I right-click the tray icon and choose Talk (starts a listening turn), Sleep/Wake (toggles sleep mode), or Quit (clean shutdown).

**Acceptance criteria**
1. A `QSystemTrayIcon` with a JARVIS icon appears at startup and persists for the app's lifetime; tooltip shows "JARVIS v<version> — <state>" (idle/listening/sleeping).
2. Context menu actions Talk, Dashboard, Sleep/Wake (checkable, reflects actual sleep state), and Quit each drive the same code paths as the hotkeys/orb menu — no duplicated logic.
3. Quit from the tray performs the same clean shutdown as the orb's quit (threads stopped, reminder store flushed); no orphaned python process.
4. If the system tray is unavailable (`isSystemTrayAvailable()` false), JARVIS starts normally with a logged warning — no crash.

**Out of scope:** minimize-to-tray for the dashboard window, animated/stateful tray icon art beyond a static icon + tooltip, Windows jump lists.
**Files touched:** new `jarvis/tray.py`, `jarvis/main.py` (wiring to talk/sleep/quit/dashboard), small icon asset under `jarvis/web/` or generated `QIcon`.

## F3 — Toast notifications
**Pitch:** Fired reminders and errors also pop native tray balloons (`QSystemTrayIcon.showMessage`), so you catch them with sound off or headphones out.

**User stories**
- As the user, when a reminder fires while I'm muted or in another app, a Windows toast shows the reminder text.
- As the user, when the brain errors (cloud key invalid, Ollama down), a toast tells me at a glance instead of only a red orb.

**Acceptance criteria**
1. Every fired reminder (including missed-on-startup announcements) raises a toast with title "Reminder" and the message text, in addition to speech and the notifications-center entry.
2. Backend/tool errors that already post to the notifications center also raise a toast (Warning icon); toasts are rate-limited to at most 1 error toast per 30 s to avoid storms.
3. Toasts are suppressed while sleep mode is active EXCEPT reminders (privacy off ≠ deaf to alarms); this behavior is covered by a config flag in `config.py`.
4. Clicking a toast (messageClicked) opens the dashboard with the notifications panel open.

**Out of scope:** WinRT action-button toasts, per-notification-type user preferences UI, toast history (the bell already keeps history).
**Files touched:** `jarvis/tray.py` (showMessage helper — F3 depends on F2), `jarvis/main.py`/`jarvis/dashboard.py` (route existing notification events through it), `jarvis/config.py` (flag).

## F4 — Knowledge lookup tool
**Pitch:** "Who is Nikola Tesla?" answered from Wikipedia's free REST API — gives small local models real facts instead of hallucinations.

**User stories**
- As the user on a 1B–3B local model, I ask "who is Marie Curie?" and get an accurate spoken two-sentence summary.
- As the user, I ask "tell me more" and JARVIS continues from the fetched extract, not from model memory.

**Acceptance criteria**
1. New brain tool `lookup_knowledge(query)` calls `https://en.wikipedia.org/api/rest_v1/page/summary/<title>` (urllib, no key), following the search fallback (`/w/rest.php/v1/search/title`) when the direct title 404s.
2. The tool returns the extract (≤ ~1200 chars) to the model; the spoken answer is grounded in it, and disambiguation pages produce a spoken "did you mean" with the top options.
3. Network failure or no-result returns a graceful spoken message within the existing 10 s-class tool timeout; never an unhandled exception.
4. Works from all backends via the existing tool dispatch; a unit test covers title-hit, search-fallback, and no-result paths with mocked HTTP.

**Out of scope:** full-article retrieval/RAG, multi-language wikis, images, caching beyond a single in-session dict.
**Files touched:** new `jarvis/knowledge.py`, `jarvis/brain.py` (schema + dispatch + one system-prompt sentence steering "use the tool for factual questions").

## F5 — News headlines tool
**Pitch:** "What's the news?" reads top headlines from free RSS feeds (stdlib `xml.etree`), with an optional one-liner in the daily briefing.

**User stories**
- As the user, I say "what's the news?" and hear the top 5 headlines from my configured feeds.
- As the user, my morning briefing ends with "Top story: …" so I get news without asking.

**Acceptance criteria**
1. New brain tool `get_news(topic?)` fetches the feeds in `JARVIS_NEWS_FEEDS` (default: BBC World + a tech feed), parses RSS/Atom with `xml.etree.ElementTree`, dedupes, and returns the top 5 titles + sources.
2. Spoken output is headline-only (no URLs read aloud); the tool result includes links so the model can offer "open the first story" via the existing browser tools.
3. A feed that is down or malformed is skipped with a log line; only if ALL feeds fail does the user hear "I couldn't reach the news right now".
4. `daily_briefing` appends the single top headline when news is enabled (`JARVIS_BRIEFING_NEWS=1`, default on) and stays silent about news on failure — the briefing never breaks because of a feed.

**Out of scope:** per-topic feed discovery/search, article summarization, paywalled sources, notification-center news items.
**Files touched:** new `jarvis/news.py`, `jarvis/brain.py` (schema + dispatch), `jarvis/briefing.py` (one-liner), `jarvis/config.py` + `.env.example` (feed list, toggle).

## F6 — Weather forecast tool
**Pitch:** "Will it rain tomorrow?" via Open-Meteo's daily forecast — same keyless API already powering current conditions in `weather.py`.

**User stories**
- As the user, I ask "will it rain tomorrow?" or "what's the weather this weekend?" and get max/min temps and precipitation outlook per day.
- As the user, my briefing can say "rain expected around noon" so I grab an umbrella.

**Acceptance criteria**
1. `fetch_weather` (or a sibling `fetch_forecast`) adds Open-Meteo `daily=weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max` for up to 7 days, reusing the existing ip-api location lookup and HTTP/error handling.
2. New brain tool `get_forecast(day_phrase?)` answers "tomorrow", a weekday name, or "this week" with a ≤ 2-sentence spoken summary including precipitation chance.
3. Location or API failure yields the same graceful spoken fallback style as current conditions; the dashboard's existing weather widget is unchanged and unbroken.
4. Weather codes map to the existing human-readable description table (extended if needed) — no raw numbers spoken.

**Out of scope:** hourly forecasts, severe-weather alerts, multiple/saved locations, changing the dashboard weather widget to show forecast.
**Files touched:** `jarvis/weather.py`, `jarvis/brain.py` (schema + dispatch), optionally `jarvis/briefing.py` (umbrella line).

## F7 — Calculator & unit conversion tool
**Pitch:** Exact math via a safe AST evaluator — "what's 18% of 2350", "230 pounds in kg" — because local models reliably get arithmetic wrong.

**User stories**
- As the user, I ask "what's 18 percent of 2350" and get exactly 423, computed not guessed.
- As the user, I say "convert 230 pounds to kilograms" and get the right figure to a sensible precision.

**Acceptance criteria**
1. New brain tool `calculate(expression)` evaluates arithmetic via `ast.parse` whitelisting (numbers, + − × ÷ // % **, parentheses, unary minus, `round/abs/min/max`, `math` constants/functions) — `eval` is never called on raw input; anything outside the whitelist returns a spoken "I can't compute that".
2. Percent phrasing works: "18% of 2350", "what's 15 percent off 80" produce correct results (tool or prompt guidance normalizes to an expression).
3. Unit conversion covers at minimum: kg↔lb, kg↔stone, km↔miles, m↔ft, cm↔in, °C↔°F, L↔gal, km/h↔mph via a conversion table in the same tool (`convert(value, from, to)` or a units arg).
4. Unit tests cover operator whitelist rejection (e.g. `__import__`, attribute access), percent forms, and every conversion pair both directions.

**Out of scope:** symbolic algebra, currency (needs live keyed rates), date arithmetic, graphing.
**Files touched:** new `jarvis/calc.py`, `jarvis/brain.py` (schemas + dispatch + system-prompt sentence "always use calculate for arithmetic").

## F8 — Dictation mode
**Pitch:** "Type this: Hello world" sends Unicode keystrokes into whatever window has focus (ctypes `SendInput`), turning JARVIS into system-wide dictation.

**User stories**
- As the user with Notepad or a browser form focused, I say "type this: meeting moved to Thursday" and the text appears at my cursor.
- As the user, I say "press enter" / "new line" after dictating and the keystroke is sent.

**Acceptance criteria**
1. New brain tool `type_text(text)` injects text via `SendInput` with `KEYEVENTF_UNICODE` (per-character, no keyboard-layout dependence); emoji/accents in the transcript are typed correctly or skipped with a log, never crash.
2. Injection targets the current foreground window and never JARVIS's own dashboard: if a JARVIS window is foreground, the user hears "focus the window you want me to type into" instead.
3. A companion `press_key(key)` supports enter/tab/backspace at minimum; both tools speak a short confirmation only AFTER typing completes so TTS audio can't interleave with slow typing.
4. Typing 500 characters completes in under ~3 s and is not garbled in Notepad (manual QA check on the release checklist).

**Out of scope:** continuous free-dictation mode (open-mic streaming), voice editing commands ("delete last word"), typing into elevated/admin windows (blocked by Windows), hotstring expansion.
**Files touched:** new `jarvis/dictation.py` (ctypes SendInput), `jarvis/brain.py` (schemas + dispatch), `jarvis/main.py` (foreground-window guard helper if needed).

## F9 — Voice-controlled focus sessions
**Pitch:** "Start a 25 minute focus session" drives the dashboard's existing Focus card over the Python→JS bridge, with a spoken completion announcement.

**User stories**
- As the user, I say "start a 25 minute focus session" and the dashboard Focus timer starts counting down that duration.
- As the user, when the session ends JARVIS says "focus session complete — take a break", even if the dashboard window is closed.

**Acceptance criteria**
1. New brain tools `start_focus(minutes?)` (default 25), `stop_focus`, and `focus_status` drive the Focus card via the existing web-bridge (`runJavaScript`/QWebChannel) — the card's buttons and the voice path control the SAME timer state, source-of-truth on the Python side so it survives a dashboard close/reopen.
2. Completion triggers a spoken announcement through the existing announcement queue plus a notifications-center entry (and a toast once F3 lands).
3. "Stop the focus session" cancels cleanly; "how long left on my focus?" answers with minutes/seconds remaining.
4. Starting a session while one is running replaces it after a spoken confirmation of the old one being discarded.

**Out of scope:** pomodoro cycle automation (auto short/long breaks), focus statistics/history, Do-Not-Disturb/app-blocking during sessions.
**Files touched:** `jarvis/web/dashboard.html` (Focus card JS refactored to accept bridge commands / report state), `jarvis/dashboard.py` (bridge methods), `jarvis/brain.py` (schemas + dispatch), `jarvis/main.py` (completion announcement wiring).

## F10 — Conversation history viewer
**Pitch:** A dashboard card/tab to browse and search everything you and JARVIS have ever said, reading the existing `jarvis_data/history.jsonl`.

**User stories**
- As the user, I open a History tab on the dashboard and scroll recent conversations grouped by day, newest first.
- As the user, I type "wifi password" into its search box and instantly see every past exchange mentioning it.

**Acceptance criteria**
1. A History view on the dashboard lists user/assistant turns from `HISTORY_LOG_PATH` with timestamps, grouped by day, paginated/lazy-loaded (initial load ≤ 200 turns; older loads on scroll) so a large history.jsonl can't freeze the HUD.
2. Case-insensitive substring search filters across the full file server-side (Python bridge does the filtering, not JS over the whole file) and highlights matches; empty results show "no matches".
3. Malformed/partial JSONL lines are skipped silently; a missing or empty history file shows a friendly empty state.
4. The view is read-only and reflects new turns after a manual refresh or tab re-open (no live streaming requirement); "wipe your memory" leaves the view showing the empty state afterwards.

**Out of scope:** editing/deleting individual turns, export, semantic search, cross-linking turns to the reminders/notes they created.
**Files touched:** `jarvis/web/dashboard.html` (tab/card + search UI), `jarvis/dashboard.py` (bridge: read/filter/paginate history), possibly `jarvis/memory.py` (shared read helper).

---

## Workstreams

- **A — Information tools (F4 knowledge, F5 news, F6 forecast, F7 calculator):** four independent brain tools + small modules. *Integration risk:* all four merge into `brain.py`'s `ALL_TOOLS`/dispatch and the system prompt — land behind one coordinated brain.py merge to avoid conflict churn, and watch total tool-count/prompt size on 1B local models.
- **B — Presence & time (F1 recurring reminders, F2 tray, F3 toasts):** reminders store evolution plus the new tray surface. *Integration risk:* F3 depends on F2's tray object and on F1's fire events — build F2 first; recurring store changes must stay backward-compatible with existing `reminders.json` files.
- **C — Hands & focus (F8 dictation, F9 focus sessions):** both cross the "JARVIS acts on the desktop/HUD" boundary. *Integration risk:* both touch main-thread-only surfaces (SendInput foreground checks, web bridge) from worker-thread tool calls — reuse the existing `desktop_services.py` main-thread marshalling pattern.
- **D — History viewer (F10):** self-contained dashboard feature. *Integration risk:* shares `dashboard.html` layout/tab structure with F9's Focus changes — rebase last and verify the grid/tab CSS on one screen size before release.

---

## Release-note draft (v0.3.0)

JARVIS v0.3.0 moves into your system tray and your daily routine: recurring reminders ("every day at 9 am"), native toast notifications, and a tray menu mean it's present and punctual even with the dashboard closed and the sound off. It also got smarter and more useful mid-task — Wikipedia knowledge lookups, news headlines, tomorrow's weather, an exact calculator with unit conversion, and system-wide voice dictation into any focused window. Rounding it out, voice-controlled focus sessions drive the HUD's Focus timer, and a new History tab lets you browse and search every conversation you've ever had with it.
