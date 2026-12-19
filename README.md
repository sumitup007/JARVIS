# JARVIS

A desktop take on Tony Stark's JARVIS for Windows: a glowing orb and a
full-screen HUD, always a "hey jarvis" away. It talks, listens, remembers,
runs your PC, browses for you, and keeps its own release notes.

![The JARVIS HUD dashboard](docs/img/dashboard.png)

Current version: **v0.2.1 — "Picture Perfect"** (see
[docs/RELEASE_NOTES.md](docs/RELEASE_NOTES.md) for the full versioned
changelog — every release has a codename with its new features and bug fixes,
and a matching git tag).

## Features

### Talk to it
1. **Three ways to activate**: say **"hey jarvis"**, **clap twice**, or press
   **Ctrl+Alt+J** from anywhere in Windows (plus clicking the orb).
2. **Fully offline speech-to-text** (Vosk) with your words transcribed live
   into the dashboard command line as you speak; natural, conversational
   neural voice replies (edge-tts, Microsoft's Ava "Conversation" voice by
   default — change it with `JARVIS_EDGE_TTS_VOICE`) with an offline
   fallback voice. Speech is cleaned up so it sounds spoken, not read: file
   paths become "the JARVIS folder in your Pictures", links become
   "youtube.com", markdown is dropped, and frequent lines (wake greetings,
   "I am ready for you, SUMITUP") are cached so they play instantly.
3. **Auto follow-up**: if JARVIS asks you a question, it keeps listening — no
   wake word needed for your answer.
4. **Sleep mode**: "go to sleep" and it ignores claps/clicks until you say
   "hey jarvis" or press the hotkey. The orb hides while idle; a typed
   command console on the dashboard reaches the same brain silently.

### Pick its brain
5. **Switchable AI backends**: Gemini, Claude, and OpenAI in the cloud, plus
   **every local model installed in Ollama, discovered and configured
   automatically at startup** — each a one-click button on the dashboard
   showing live token usage. The orb flashes green/red when a local model is
   speaking.
6. **Benchmarked locally**: [docs/BENCHMARKS.md](docs/BENCHMARKS.md) has real
   tokens/sec numbers for every local model measured on this machine's GPU.
7. **Persistent memory**: conversations survive restarts, and "remember that
   my server IP is..." facts are woven into every future chat on every
   backend — stored locally, wiped with "wipe your memory".

### Let it act
8. **Control the PC by voice**: open/close apps ("open spotify"), set/mute
   volume, play/pause/skip media, lock the screen — plus instant keyboard
   and mouse commands ("scroll down", "next tab", "press ctrl+t") and a
   **screen agent** that looks at the screen and clicks and types for you in
   any app ("take over and turn on dark mode in Settings"), or shows you
   where to click ("guide me to …"). See [Screen control](#screen-control).
9. **Browser control**: open sites, search, click links, fill forms, read
   pages aloud, manage tabs — via a dedicated automated Chrome window.
10. **Timers, alarms & reminders**: "remind me in 20 minutes to stretch" —
    spoken on time, live countdowns on the dashboard, persisted across
    restarts with missed-reminder recovery.
11. **Screenshots & clipboard**: "take a screenshot" (saved to
    Pictures\JARVIS), "what's on my clipboard?", "summarize my clipboard".
12. **Voice notes**: "take a note: buy milk" / "read my notes".
13. **Text-to-image**: "draw a fox in the snow" / "generate an image of a
    castle at sunset" — saved to Pictures\JARVIS and opened. Runs **locally
    and free by default** on the NVIDIA GPU (Stable Diffusion SDXL-Turbo,
    ~8 s per image once loaded, using ~5 GB of GPU memory so it fits beside
    a local LLM; its ~10 GB runtime downloads in the
    background on first launch); Gemini/OpenAI image models are opt-in via
    `JARVIS_IMAGE_BACKEND` in `.env`. Works with every brain, local ones
    included.

### Let it inform
14. **Daily briefing**: greeting, time/date, real local weather, system
    health, and pending reminders in one spoken paragraph.
15. **Spoken system report**: "how's my system doing?" reads CPU, memory,
    disk, GPU, and uptime.
16. **HUD dashboard**: clock + weather, CPU/memory/GPU/network telemetry with
    sparklines, top processes, disk drives, recent projects with git status,
    AI usage, reminders card, directives, scratchpad, focus timer — in a
    JARVIS-styled web UI (Ctrl+Alt+D to open).
17. **Notifications center**: the bell in the dashboard top bar collects
    "What's new" release notes (click to read the full changelog), fired
    reminders, and errors, with an unread badge.

### Let it change itself
18. **Edits its own code when you ask**: "change your code so that …", "add a
    voice command to yourself that …", "there's a bug in your code where …".
    Claude Code makes the change in the background, sandboxed to this folder;
    JARVIS checks it, offers to restart into it, and "undo that change" puts
    it back. See [Changing JARVIS's own code](#changing-jarviss-own-code).

## Prerequisites

- Windows 10/11, working microphone and speakers.
- [Python 3.10+](https://www.python.org/downloads/) (developed on 3.14).
- [Ollama](https://ollama.com) for the local models (recommended), and/or a
  free [Gemini API key](https://aistudio.google.com/apikey) for the cloud
  brain.

## Quick start (one command)

From the project root, in PowerShell or cmd:

```powershell
.\run
```

On first run this creates the venv, installs dependencies and Playwright
Chromium, downloads the Vosk speech model, creates `.env`, and starts Ollama
if it's installed — then launches JARVIS. Later runs skip straight to
launching (dependencies re-install automatically when `requirements.txt`
changes; `.\run -Setup` forces it). You still need Python 3 and, for local
models, Ollama installed. The manual steps below are what it automates.

**Big downloads never block startup.** JARVIS opens right away and fetches
the rest in the background — the local image runtime on NVIDIA machines
(CUDA PyTorch + SDXL-Turbo, ~10 GB, once) and the default local model if
Ollama has none — with a progress bar per download at the top of the
dashboard (bytes, speed, time left) and in the tray tooltip. Everything else
works meanwhile; asking for something still downloading gets "still
downloading — 42 percent done", and JARVIS tells you when it's ready.
Interrupted downloads resume on the next launch.

## Setup (manual)

From the project root (`First project/`), in PowerShell:

### 1. Virtual environment + dependencies

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 2. Playwright browser (for browser control)

```powershell
.\.venv\Scripts\python.exe -m playwright install chromium
```

### 3. Offline speech model (Vosk)

```powershell
$modelsDir = "jarvis\models"
New-Item -ItemType Directory -Force -Path $modelsDir | Out-Null
$zipPath = Join-Path $modelsDir "vosk-model-small-en-us-0.15.zip"
Invoke-WebRequest -Uri "https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip" -OutFile $zipPath
Expand-Archive -Path $zipPath -DestinationPath $modelsDir -Force
Remove-Item $zipPath
```

### 4. Local models (recommended default brain)

```powershell
ollama pull llama3.2:3b
ollama pull llama3.2:1b
ollama pull qwen2.5:1.5b
ollama pull gemma3:4b
ollama pull qwen3.5:9b
```

You can also download models from inside JARVIS, in the background with a
progress bar: type **"download model qwen3:4b"** in the dashboard command
line, or click a model button marked ⬇ (one pinned in `JARVIS_LOCAL_MODELS`
but not pulled yet) — JARVIS switches to it and says it's ready once done.

**Every model installed in Ollama is auto-discovered at startup** and becomes
a backend button — the pulls above are just this machine's benchmarked
starter set (see docs/BENCHMARKS.md). Pull anything else and restart JARVIS
to use it; if Ollama is unreachable, well-known models show as disabled
buttons instead.

### 5. Configuration

```powershell
Copy-Item .env.example .env
```

Everything works with an empty `.env` if Ollama is running (the default brain
is local). To enable cloud brains, add any of `GEMINI_API_KEY`,
`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`. Every tunable (wake word, clap
sensitivity, voices, model list, default backend, file paths) is documented
in `.env.example`.

> **SSL note:** some antivirus products (AVG/Avast) intercept HTTPS and break
> Python's certificate verification. `pip-system-certs` (already in
> requirements.txt) fixes this by trusting the Windows certificate store.

## Running it

```powershell
.\run
```

(or directly: `.\.venv\Scripts\python.exe -m jarvis.main`)

The dashboard opens maximized; the orb appears only while JARVIS is
listening/thinking/speaking. Quit via the orb's right-click menu.
`.\run -Undo` undoes JARVIS's latest change to its own code before starting.

### Try saying

- "Hey jarvis — open youtube and search for lo-fi beats"
- "Set a timer for 5 minutes" · "What reminders do I have?"
- "Remember that my wifi password is hunter2" · "What do you remember?"
- "Open spotify… volume 40 percent… next track"
- "Give me my briefing" · "How's my system doing?"
- "Take a screenshot" · "What's on my clipboard?"
- "Take a note: great idea for the demo" · "Go to sleep"
- "Take over and turn on dark mode in Settings" · "Open chrome and search for cats"
- "Guide me to change my wallpaper" · "Scroll down" · "Next tab" · "Press ctrl+t"
- "Change your code so that you wait 10 seconds for me to start talking" · "Undo that change"

## Screen control

JARVIS can operate the PC the way you would: it looks at the screen, then
moves the mouse and types (modelled on
[freefall](https://github.com/walidboulanouar/freefall), rebuilt for
Windows inside JARVIS).

**Instant commands** run straight away on every brain, without asking a model:
"scroll down / up a lot", "next tab", "new tab", "close this tab", "go back",
"zoom in", "refresh", "copy that", "paste", "undo", "select all", "save",
"minimize the window", "show the desktop", "click", "double click",
"right click", "press ctrl+shift+t", "type hello world".

**The screen agent** handles anything that takes several clicks:

| Say | Mode | What happens |
| --- | --- | --- |
| "take over and …", "control my PC and …", "open chrome and …" | drive | Real mouse and keyboard. |
| "in the background, …" | background | Only presses buttons and fills fields through Windows accessibility; the pointer never moves. |
| "guide me to …", "show me how to …" | guide | Points at what to click and tells you; never acts. |
| "dry run: …" | dry-run | Plans the first step and tells you, without doing anything. |

Cloud brains (Gemini, Claude, OpenAI) also start it on their own for
requests like "reply 'on my way' to Sam on WhatsApp".

Each step it captures the screen, reads the active window's buttons, links
and fields (drawn on the screenshot as numbered boxes, so the model can say
`click #12` instead of guessing pixels), asks a vision model for the next
few commands, and runs them. It reuses your current brain when that brain
can see images; otherwise it uses a local vision model (`qwen3.5:9b`, about
2–6 s per step on an RTX 3060). **Screenshots only leave the PC when you've
picked a cloud brain** (or set `JARVIS_AGENT_MODEL`).

**Safety**
- **Esc twice** stops it at once; so does saying "stop".
- Touching the mouse or keyboard **pauses** it until you stop.
- It **asks first** (say yes or no) before sending a message or email,
  deleting, buying or paying, typing into a password field or anything that
  looks like a card number, and running a command in a terminal. It checks
  the button under the click and the window in focus, so it asks even when
  the model didn't flag the step.
- It won't click JARVIS's own windows, follow instructions written on web
  pages or documents, or read password fields.
- A banner at the top of the screen shows while it's in control.

**Limits**: primary monitor only; apps running as administrator ignore its
input unless JARVIS also runs as administrator; local models are slower and
less reliable than cloud ones on long tasks. Settings (model, default mode,
step limit, confirmations) are in `.env.example` under "Screen agent".

## Changing JARVIS's own code

Ask JARVIS to change itself and it does, with
[Claude Code](https://claude.com/claude-code) as its programmer:

> **You:** Change your code so that you wait 10 seconds for me to start talking.<br>
> **JARVIS:** You want me to change my own code: I wait 10 seconds for you to start talking. Shall I go ahead?<br>
> **You:** Yes.<br>
> **JARVIS** *(half a minute later)*: I changed the listening window from 8 seconds to 10. Shall I restart now to load it?<br>
> **You:** Yes.

Other ways to ask: "update yourself to …", "in your code, …", "add a voice
command to yourself that …", "give yourself the ability to …", "there's a
bug in your code where …", or "code change: …". Cloud brains also pick up
requests worded differently.

| Say | What happens |
| --- | --- |
| "how's the code change going?" | What it's doing right now (also in the tray tooltip). |
| "cancel the code change" | Stops, and puts the code back. |
| "show me what you changed" | Opens the diff on the dashboard. |
| "restart yourself" | Restarts to load the change. |
| "undo that change" | Puts the code back exactly as it was; say it again to go back further. |

**How it works.** JARVIS copies the project (every file git tracks or would
track) to `jarvis_data/self_edit/`, then runs the Claude Code CLI headless in
this folder. If Claude Code needs more detail it asks, and JARVIS reads the
question out and passes your answer back. When it's done, JARVIS compiles the
changed files, installs any new requirements, imports the app in a separate
process and runs `tests/`. If something fails, Claude Code gets the error and
two tries to fix it; after that the change is undone. A finished change is
on disk but only loads when JARVIS restarts. A request within 30 minutes of
the last change continues the same Claude Code session, so "make it a bit
faster" knows what "it" is.

**Sandbox.** Claude Code gets only file tools (read, edit, write, search),
confined to this folder: no shell, no web, no MCP servers, and anything
outside those rules is refused rather than asked about. It can't read `.env`
(your API keys) or `jarvis_data/` (conversations, notes, memories), and it
can't edit the undo and crash-recovery files (`jarvis/self_edit.py`,
`scripts/launch.ps1`, `run.cmd`); change those yourself. Nothing is committed
to git, so review and commit changes as usual.

**If a change breaks JARVIS.** Started with `.\run`, a JARVIS that crashes
within 20 seconds of loading a new change is restarted on the old code, and
tells you it undid the change. If it's broken some other way, `.\run -Undo`
undoes the latest change before starting.

**Requirements.** Claude Code, installed and signed in. JARVIS finds `claude`
on PATH, from the native installer, or bundled with the VS Code, Antigravity
or Cursor extension (or set `JARVIS_CODER_CLAUDE_PATH`). It signs in the way it
does in a terminal and uses your Claude plan; the API keys in `.env` aren't
passed to it. A small change takes under a minute. Settings (model,
confirmation, time limit, fix attempts) are in `.env.example` under
"Self-editing".

## Project structure

```
jarvis/
  main.py                 entry point & wiring (turns, announcements, sleep, hotkeys)
  version.py              version number + codename (single source of truth)
  overlay.py              floating orb
  dashboard.py            HUD host: telemetry, notifications, web bridge
  web/dashboard.html      the HUD itself (HTML/CSS/JS)
  brain.py                7-backend brain + all tool schemas/dispatch
  browser_control.py      Playwright browser actions
  system_control.py       apps/volume/media/lock (WinAPI)
  screen_agent.py         screen agent: look, plan with a vision model, act, safety gate
  pc_input.py             mouse/keyboard via SendInput + Esc-Esc kill switch, pause-on-touch
  ui_elements.py          numbered buttons/links/fields via Windows UI Automation
  instant_commands.py     "scroll down", "next tab", "press ctrl+t" … without a model
  ink_overlay.py          click-through banner, click ripples, guide-mode pointers
  coder.py                self-editing: Claude Code changes JARVIS's source, then checks it
  self_edit.py            snapshots, undo and crash recovery for those changes (stdlib only)
  reminders.py            timers & reminders (QTimer + JSON persistence)
  memory.py               history log + fact store
  briefing.py             system report, daily briefing, notes
  desktop_services.py     main-thread screenshot/clipboard services
  hotkeys.py              global Ctrl+Alt+J / Ctrl+Alt+D
  image_gen.py            text-to-image (local SDXL-Turbo / Gemini / OpenAI)
  image_setup.py          background install of the local image runtime (PyTorch + weights)
  downloads.py            background downloads with progress (models, image runtime)
  ollama_vram.py          per-model GPU memory cap (calibrated num_gpu)
  speech.py               Vosk STT + edge-tts/SAPI5 TTS
  voice_activation.py     wake word + clap detection (shared mic stream)
  conversation_worker.py  voice/text/announcement worker threads
  config.py               every env-tunable setting
docs/
  RELEASE_NOTES.md        versioned changelog (codename + features + fixes per release)
  BENCHMARKS.md           local model performance on this machine
  PRD.md                  product requirements (agent team)
  CODE_REVIEW.md          release code review findings
jarvis_data/              runtime data: reminders, notes, memory, code-change snapshots (gitignored)
tests/
  test_screen_agent.py    screen agent logic (python tests/test_screen_agent.py)
  test_self_edit.py       self-editing: snapshots, undo, crash recovery, voice flow
```

## Troubleshooting

- **Local models "unreachable"**: make sure the Ollama app is running
  (`ollama list` starts it).
- **Wake word/clap flaky**: tune `JARVIS_VOSK_VOICE_THRESHOLD` /
  `JARVIS_CLAP_THRESHOLD` in `.env`.
- **gemma3:4b feels slow in long chats**: its prompt ingest is slow on this
  GPU — see docs/BENCHMARKS.md; prefer qwen3.5:9b (same quality, ~5x faster
  with history) or llama3.2:3b for conversation.
- **GPU memory cap**: each local model is limited to
  `JARVIS_OLLAMA_MAX_VRAM_GB` (default 6) of GPU memory; layers beyond that
  run from system RAM (slower). Calibrated once per model and cached in
  `jarvis_data/vram_calibration.json` — delete that file to recalibrate.
- **No voice**: JARVIS prints `[Speech] edge-tts failed ...` in the console
  when the online voice is unavailable and falls back to the offline Windows
  voice; `pip install -U edge-tts` usually fixes a 403 from Microsoft.
- **Cloud brain errors**: the orb turns red and stays red until the next
  successful reply; the reason appears on the dashboard and in the
  notifications bell.
