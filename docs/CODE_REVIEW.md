# Code Review — Release diff f0a24fd..HEAD (6 commits)

Scope: multi-local-model backends, voice system control, timers/reminders,
persistent memory, hotkeys/sleep/screenshot/clipboard, briefing/report/notes.
Reviewed whole files for context (brain.py, main.py, reminders.py, memory.py,
desktop_services.py, hotkeys.py, system_control.py, briefing.py,
browser_control.py, dashboard.py, web/dashboard.html, conversation_worker.py,
config.py). Every tool in ALL_TOOLS was traced to its handler; corrupt-file
paths were verified with a live Python probe against the actual `_load` logic.

Things that check out (verified, no findings): all 30 tool names in ALL_TOOLS
reach a working `_run_tool` branch with matching parameter names (including
every browser tool vs `BrowserController` signatures); no tool returns None;
OPENAI_TOOLS/CLAUDE_TOOLS derivations are shape-correct; no stale
`== "ollama"` comparisons remain (conversation_worker uses
`startswith("ollama")`, which matches `ollama/<model>` ids); usage-dict keys
always exist for any id `_resolve_backend` can return; memory rehydration does
not double-append (log is read once at Brain init, appended once per turn);
desktop services and the sleep tool correctly marshal to the main thread via
queued signals; `updateDashboard` tolerates the fast/slow tick split via the
`__jarvisLast` merge and `renderReminders`/`renderBrainPills` reference DOM ids
that exist.

---

## Findings (most severe first)

### 1. Malformed reminders.json crashes JARVIS at startup
- **File:** `jarvis/reminders.py:201-213` (`ReminderStore._load`)
- **Defect:** The `except (OSError, ValueError)` guard only covers I/O and
  JSON-decode errors; wrong-shape-but-valid JSON raises uncaught exceptions
  out of `ReminderStore.__init__` and kills `JarvisApp.__init__`.
- **Failure scenario (verified with venv probe):** reminders.json containing
  `[]` -> `AttributeError: 'list' object has no attribute 'get'`;
  `{"reminders": [{"message":"x","due_time":"18:00"}]}` -> `TypeError: '<=' not
  supported between 'str' and 'float'`; `{"reminders": 5}` -> `TypeError`.
  Any of these means the app will not start at all (traceback, exit) — and
  finding #5 shows the app itself can produce a corrupt file.
- **Fix:** widen the guard and validate types:
  ```python
  try:
      items = json.load(fh).get("reminders", [])
  except Exception:
      return []
  ...
  if not isinstance(item.get("due_time"), (int, float)): continue
  ```

### 2. Reminders that fire during a dashboard text command are queued and never drained
- **File:** `jarvis/main.py:206-227` (`_handle_dashboard_command`,
  `_on_dashboard_reply`, `_on_dashboard_error`)
- **Defect:** `_on_reminder_announce` queues the announcement whenever
  `_is_busy()` is true, but the queue is only drained in `_on_turn_finished`
  (voice turns) and `_on_announcement_finished`. `TextCommandWorker`
  completion drains nothing.
- **Failure scenario:** user types "remind me in 10 seconds to check the oven"
  in the console, then types another command; the reminder comes due while the
  (slow local) model is thinking -> it lands in `_announcement_queue` and is
  never spoken unless some unrelated voice turn or later reminder happens to
  fire. "JARVIS will announce each one aloud when it's due" silently breaks.
- **Fix:** connect the text worker's completion to the same drain, e.g. in
  `_handle_dashboard_command`:
  `self.text_worker.finished.connect(self._maybe_drain_announcements)` where
  the helper speaks `self._announcement_queue.pop(0)` if non-empty and not busy.

### 3. Empty JARVIS_LOCAL_MODELS (or a typo'd JARVIS_DEFAULT_BACKEND) crashes startup
- **File:** `jarvis/brain.py:379` + `brain.py:414-424` (`Brain.__init__` /
  `_resolve_backend`), crash surfaces at `jarvis/main.py:47`
- **Defect:** `Brain.__init__` eagerly resolves `config.DEFAULT_BACKEND`;
  `_resolve_backend` raises `ValueError` for the legacy alias "ollama" when
  `LOCAL_MODELS` is empty, and for any unknown name. Nothing catches it.
- **Failure scenario:** user sets `JARVIS_LOCAL_MODELS=` (blank, e.g. to go
  cloud-only) but leaves `JARVIS_DEFAULT_BACKEND` unset (defaults to
  "ollama") -> `ValueError: No local models configured` inside
  `JarvisApp.__init__` -> app exits with a traceback before any UI appears.
  Same for a simple typo like `JARVIS_DEFAULT_BACKEND=calude`.
- **Fix:** in `Brain.__init__`, wrap the resolution:
  ```python
  try:
      self.active_backend = self._resolve_backend(config.DEFAULT_BACKEND)
  except ValueError as exc:
      print(f"[Brain] {exc}; falling back to gemini")
      self.active_backend = "gemini"
  ```
  (or pick the first configured backend).

### 4. Race: mic can be resumed while a reminder announcement is speaking
- **File:** `jarvis/main.py:116-122` (`_on_turn_finished`) vs
  `main.py:126-132` (`_on_reminder_announce`)
- **Defect:** `finished_turn` is emitted (queued) from the worker's `finally`,
  after which the thread dies. A sweep-timer tick already in the main-thread
  event queue can run first, see `isRunning() == False` on all workers (not
  busy), and start an AnnounceWorker with `suspend()`. The still-pending
  `_on_turn_finished` then runs, finds `_announcement_queue` empty, and calls
  `voice_activation.resume()` while the announcement is mid-TTS.
- **Failure scenario:** a reminder comes due within the ~event-loop-lag window
  of a voice turn ending -> voice activation listens during JARVIS's own
  announcement speech; the wake word / clap detector can trigger off the TTS
  audio, and `resume()` gets called a second time when the announcement ends.
- **Fix:** in `_on_turn_finished`, only resume when no announcement is active:
  `elif not (self.announce_worker and self.announce_worker.isRunning()):
  self.voice_activation.resume()`.

### 5. ReminderStore._save can run concurrently from two threads on the same tmp file
- **File:** `jarvis/reminders.py:221-232` (`_save`)
- **Defect:** `_save` is deliberately called without the lock, from worker
  threads (`add_reminder`, `cancel_reminder`) and from the main thread
  (`_sweep`, `_load`). Both writers use the identical `reminders.json.tmp`
  path with no serialization.
- **Failure scenario:** a reminder fires (main-thread `_sweep` -> `_save`) at
  the same moment a brain tool adds one (worker `add_reminder` -> `_save`):
  interleaved writes to the same tmp file, or `tmp.replace()` hitting a
  `PermissionError` on Windows while the other thread holds the handle. Worst
  case the interleaved tmp is promoted -> corrupt reminders.json -> finding #1
  bricks the next startup.
- **Fix:** add a dedicated `self._save_lock = threading.Lock()` and wrap the
  whole `_save` body (snapshot + write + replace) in it.

### 6. Backend pills are torn down and rebuilt every second, eating clicks
- **File:** `jarvis/web/dashboard.html:2117-2143` (`renderBrainPills`), driven
  by `dashboard.py:_push_update` on the 1 s fast tick
- **Defect:** `renderBrainPills` replaces `container.innerHTML` and re-binds
  click listeners on every fast tick, unconditionally. (Pattern predates this
  release, but the release grew the row count to 7 pills and made switching
  local models a primary flow.)
- **Failure scenario:** user presses a model pill; if the 1 s tick lands
  between mousedown and mouseup the button element is destroyed and no click
  event fires -> intermittently dead backend-switch clicks; hover states also
  flicker.
- **Fix:** serialize the rows (`JSON.stringify`) and skip the rebuild when
  unchanged, or use one delegated click listener on `#backend-pills` and only
  patch classes/text.

---

## Lower-priority items (max 5)

1. **`jarvis/system_control.py:310-312`** — in the keybd_event fallback,
   `set_volume(mute=False)` (an explicit "unmute") sends VK_VOLUME_MUTE, which
   *mutes* an unmuted system, and the reply "Toggled mute." doesn't match what
   the user asked. Suggest: when `mute is False` in the fallback, press
   VOLUME_UP once instead (unmutes without changing much) or say "I can only
   toggle mute right now."
2. **`jarvis/brain.py:411,420-423`** — `_resolve_backend` lowercases the input
   but compares against `config.LOCAL_MODELS` case-sensitively; a model listed
   as e.g. `Gemma3:4B` in `JARVIS_LOCAL_MODELS` renders as a dashboard pill
   whose click always fails with "Unknown backend: ollama/gemma3:4b". Compare
   case-insensitively (or don't lowercase past the cloud-name check).
3. **`jarvis/brain.py:441-445`** — after the `wipe_memory` tool deletes
   history.jsonl, `ask()` immediately re-logs the wiping turn via
   `memory.append_turn`, so "conversation history ... are gone" is false: one
   turn survives and rehydrates on next start. Skip `append_turn` when the
   turn ran `wipe_memory` (e.g. set a flag in `_run_tool`).
4. **`jarvis/brain.py:389-392`** — `Brain.reset()` is dead code: no caller
   anywhere in the package (the old reset path was removed). Delete it or wire
   it to a UI action.
5. **`jarvis/web/dashboard.html:1954`** — the reminders card prints
   `at ${due_display}`, but `due_display` already embeds a day prefix, so
   tomorrow's items read "at tomorrow 6:30 PM" and dated ones "at Jul 15
   9:00 AM". Drop the hardcoded "at " (the Python side already formats fully).

---

## Verdict

**SHIP AFTER CRITICAL FIXES.**

Findings 1-3 are small, contained fixes but real user-facing breakage: #1 and
#3 are startup crashes reachable from ordinary configuration/disk states (and
#5 gives the app a way to corrupt its own file into #1), and #2 silently drops
the product's core reminder promise. Findings 4-6 can ride the next patch.
The tool-dispatch surface, backend-id refactor, memory persistence, and the
cross-thread architecture (queued signals, lock-guarded store, main-thread Qt
services) are otherwise solid.
