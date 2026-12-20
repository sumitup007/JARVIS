# JARVIS guide

The [README](../README.md) is the short version. This guide covers everything
else.

- [Features](#features)
- [Talking to JARVIS](#talking-to-jarvis)
- [Setup](#setup)
- [Running it](#running-it)
- [Screen control](#screen-control)
- [Changing JARVIS's own code](#changing-jarviss-own-code)
- [GPU and system memory](#gpu-and-system-memory)
- [Project structure](#project-structure)
- [Troubleshooting](#troubleshooting)

## Features

### Talk to it
1. **Three ways to activate**: say **"hey jarvis"**, **clap twice**, or press
   **Ctrl+Alt+J** from anywhere in Windows. Clicking the orb works too.
2. **Always listening**: one microphone stream stays open the whole time.
   After each reply JARVIS keeps listening for your next sentence, with no wake
   word, and you can talk over it to interrupt. See
   [Talking to JARVIS](#talking-to-jarvis).
3. **Fully offline speech-to-text** (Vosk): your words show up live in the
   dashboard command line as you speak.
4. **A natural voice**: replies use a neural voice (edge-tts, Microsoft's Ava
   "Conversation" voice by default; change it with `JARVIS_EDGE_TTS_VOICE`),
   with an offline fallback voice. Speech is cleaned up so it sounds spoken,
   not read:
   - file paths become "the JARVIS folder in your Pictures";
   - links become "youtube.com";
   - markdown is dropped;
   - frequent lines, like greetings and "I am ready for you, SUMITUP", are
     cached so they play instantly.
5. **Your name**: it calls you SUMITUP, sir or master (`JARVIS_USER_NAME`,
   `JARVIS_USER_TITLES`).
6. **Sleep mode**: say "go to sleep" and it ignores claps and clicks until you
   say "hey jarvis" or press the hotkey. The orb hides while idle. The typed
   command console on the dashboard reaches the same brain silently.

### Pick its brain
7. **Switchable AI backends**: Gemini, Claude and OpenAI in the cloud.
   **Every local model installed in Ollama is found and set up automatically
   at startup.** Each backend is a one-click button on the dashboard that
   shows live token usage. The orb flashes green or red when a local model is
   speaking.
8. **Benchmarked locally**: [BENCHMARKS.md](BENCHMARKS.md) has real
   tokens/sec numbers for every local model, measured on this machine's GPU.
9. **Persistent memory**: conversations survive restarts. Facts you give it
   ("remember that my server IP is...") are used in every future chat, on
   every backend. They're stored locally; "wipe your memory" deletes them.

### Let it act
10. **Control the PC by voice**:
    - open and close apps ("open spotify"), set or mute the volume,
      play/pause/skip media, lock the screen;
    - instant keyboard and mouse commands ("scroll down", "next tab", "press
      ctrl+t");
    - a **screen agent** that looks at the screen and clicks and types for
      you in any app ("take over and turn on dark mode in Settings"), or shows
      you where to click ("guide me to …"). See
      [Screen control](#screen-control).
11. **Browser control**: open sites, search, click links, fill forms, read
    pages aloud and manage tabs, through a dedicated automated Chrome window.
12. **Timers, alarms and reminders**: "remind me in 20 minutes to stretch".
    They're spoken on time and counted down live on the dashboard. They
    survive restarts, and ones missed while JARVIS was closed are recovered.
13. **Screenshots and clipboard**: "take a screenshot" (saved to
    Pictures\JARVIS), "what's on my clipboard?", "summarize my clipboard".
14. **Voice notes**: "take a note: buy milk" / "read my notes".
15. **Text-to-image**: "draw a fox in the snow" / "generate an image of a
    castle at sunset". Pictures are saved to Pictures\JARVIS and opened.
    - It runs **locally and free by default** on the NVIDIA GPU, with Stable
      Diffusion SDXL-Turbo: about 8 s per image once loaded.
    - It uses about 5 GB of GPU memory while drawing, so it fits beside a
      local LLM.
    - Its ~10 GB runtime downloads in the background on first launch.
    - Gemini and OpenAI image models are opt-in via `JARVIS_IMAGE_BACKEND` in
      `.env`.
    - It works with every brain, local ones included.

### Let it inform
16. **Daily briefing**: greeting, time and date, real local weather, system
    health and pending reminders in one spoken paragraph.
17. **Spoken system report**: "how's my system doing?" reads out CPU, memory,
    disk, GPU and uptime.
18. **HUD dashboard** (Ctrl+Alt+D), a JARVIS-styled web UI with:
    - clock and weather;
    - a voice panel that shows who's talking;
    - CPU, memory, GPU, disk and network telemetry with sparklines. Memory is
      split by who uses it, and the local model's GPU limit is marked;
    - top processes, and recent projects with their git status;
    - AI usage, reminders, directives, a scratchpad and a focus timer.
19. **Notifications center**: the bell in the dashboard top bar collects
    "What's new" release notes (click one to read the full changelog), fired
    reminders and errors, with an unread badge.

### Let it change itself
20. **Edits its own code when you ask**: "change your code so that …", "add a
    voice command to yourself that …", "there's a bug in your code where …".
    - Claude Code makes the change in the background, sandboxed to this
      folder.
    - JARVIS checks the change and offers to restart into it.
    - "Undo that change" puts the code back.

    See [Changing JARVIS's own code](#changing-jarviss-own-code).

## Talking to JARVIS

### A conversation

1. Say **"hey jarvis"** (or clap twice, or press Ctrl+Alt+J). JARVIS says
   "Yes, sir?" and listens.
   - You can say it all in one breath: "hey jarvis, what time is it in
     London?" It picks up the request without waiting to greet you.
2. Ask your question. The ring turns lime (**HEARING**) while you talk, amber
   (**THINKING**) while it works, then blue (**SPEAKING**).
3. When it has answered, keep talking. It waits up to 10 seconds for your next
   sentence (`JARVIS_CONVERSATION_TIMEOUT`), with no wake word needed.
4. The conversation ends when:
   - you stay quiet;
   - you say "that's all", "thanks", "never mind" or "goodbye" (it replies
     with something like "Very good, sir.");
   - you say "go to sleep".

   Then it's back to waiting for "hey jarvis".

![A conversation: hearing, thinking, speaking, interrupted, listening](img/conversation.gif)

### Interrupting

While JARVIS speaks, it keeps listening:

| You say over it | It… |
| --- | --- |
| A new request ("actually, what about tomorrow?") | Stops mid-sentence and answers that instead |
| "Stop", "be quiet", "enough", "Jarvis, stop talking" | Goes quiet and waits for "hey jarvis" again |
| "Wait", "hold on", "excuse me", "hey jarvis" | Stops, says something like "Go ahead, sir." and listens |
| Something it couldn't make out over its own voice | The same: it asks rather than guesses |

"Stop the music" is a request, not "stop". So is "Stop. What's the weather?":
it stops and answers the question.

Reminders and the screen agent's spoken updates can be interrupted the same
way. "Stop" during a screen agent update also stops the agent.

### How it tells your voice from its own

No software echo cancellation runs here, so JARVIS's own voice reaches the
microphone. It copes by knowing what it's saying:

- **It matches against its script.** Every word it hears while speaking is
  compared with what it's saying. The matching allows for mishearing and
  spells numbers out, so "3:15" matches "three fifteen". Words that match are
  its own voice.
- **It needs several unexpected words.** It treats speech as yours only when
  several words in a row aren't in its script, or you say "stop", "wait" or
  "jarvis".
- **It trims the echo.** Vosk timestamps every word, so when JARVIS cuts in
  it keeps only what you said after you started. It drops the echo that was
  still arriving before it stopped.

Echo alone never interrupts it. What can go wrong: with loud speakers and a
quiet voice, a short command said entirely over JARVIS can come out garbled.
It then asks you to go ahead rather than guess.

**Headphones, or a microphone with built-in echo cancellation, solve this
completely.** On loud speakers you can also turn interrupting off with
`JARVIS_BARGE_IN=false`; it still keeps listening after each reply.

### The voice panel

The **YOU** and **JARVIS** chips light up for whoever is talking, and both
light up when you talk over it. The waveform shows your real microphone level
in lime, or JARVIS's voice in blue.

![Voice panel states](img/voice-states.png)

| Ring | Meaning |
| --- | --- |
| STANDBY | Waiting for "hey jarvis", a double clap or Ctrl+Alt+J |
| LISTENING | Your turn: just talk |
| HEARING | You're talking |
| THINKING | Working on the answer |
| SPEAKING | Answering; talk to interrupt |
| ASLEEP | Ignoring everything except "hey jarvis" and the hotkey |
| ERROR | Something failed; the reason is on the dashboard and under the bell |

### Voice settings

| Setting | Default | What it does |
| --- | --- | --- |
| `JARVIS_ALWAYS_LISTEN` | `true` | `false` means one request per wake word, with the mic off while it talks. It still listens for your answer when it asks you a question. |
| `JARVIS_CONVERSATION_TIMEOUT` | `10` | Seconds it waits for your next sentence |
| `JARVIS_BARGE_IN` | `true` | Lets you talk over it to interrupt |
| `JARVIS_OPEN_MIC` | `false` | Starts a conversation from anything you say, with no wake word. It will also answer the TV and people in the room. |
| `JARVIS_WAKE_WORD` | `hey jarvis` | Empty turns the wake word off |
| `JARVIS_VOSK_VOICE_THRESHOLD` | `150` | Mic level that counts as speech; lower it if it misses you |
| `JARVIS_USER_TITLES` | `sir,master` | What it calls you, besides `JARVIS_USER_NAME` |

## Setup

### Quick start (one command)

From the project root, in PowerShell or cmd:

```powershell
.\run
```

On first run this:
- creates the venv and installs the dependencies and Playwright Chromium;
- downloads the Vosk speech model;
- creates `.env`;
- starts Ollama if it's installed;
- launches JARVIS.

Later runs launch straight away. Dependencies re-install automatically when
`requirements.txt` changes, and `.\run -Setup` forces a re-install. You still
need Python 3 and, for local models, Ollama installed. The manual steps below
are what it automates.

**Big downloads never block startup.** JARVIS opens right away and fetches the
rest in the background:
- the local image runtime on NVIDIA machines (CUDA PyTorch + SDXL-Turbo,
  ~10 GB, once);
- the default local model, if Ollama has none.

Each download gets a progress bar at the top of the dashboard (bytes, speed,
time left) and in the tray tooltip. Everything else works meanwhile. Ask for
something that's still downloading and it replies "still downloading, 42
percent done"; it tells you when it's ready. Interrupted downloads resume on
the next launch.

### Manual setup

From the project root (`First project/`), in PowerShell.

**1. Virtual environment and dependencies**

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

**2. Playwright browser (for browser control)**

```powershell
.\.venv\Scripts\python.exe -m playwright install chromium
```

**3. Offline speech model (Vosk)**

```powershell
$modelsDir = "jarvis\models"
New-Item -ItemType Directory -Force -Path $modelsDir | Out-Null
$zipPath = Join-Path $modelsDir "vosk-model-small-en-us-0.15.zip"
Invoke-WebRequest -Uri "https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip" -OutFile $zipPath
Expand-Archive -Path $zipPath -DestinationPath $modelsDir -Force
Remove-Item $zipPath
```

**4. Local models (the default brain)**

```powershell
ollama pull llama3.2:3b
ollama pull llama3.2:1b
ollama pull qwen2.5:1.5b
ollama pull gemma3:4b
ollama pull qwen3.5:9b
```

You can also download models from inside JARVIS, in the background with a
progress bar:
- type **"download model qwen3:4b"** in the dashboard command line; or
- click a model button marked ⬇. That's a model pinned in
  `JARVIS_LOCAL_MODELS` but not pulled yet.

JARVIS switches to the new model and says it's ready once the download is
done.

**Every model installed in Ollama is found automatically at startup** and
becomes a backend button. The pulls above are just this machine's benchmarked
starter set (see [BENCHMARKS.md](BENCHMARKS.md)). To use another model, pull
it and restart JARVIS. If Ollama is unreachable, well-known models show as
disabled buttons instead.

**5. Configuration**

```powershell
Copy-Item .env.example .env
```

Everything works with an empty `.env` if Ollama is running, because the
default brain is local. To enable cloud brains, add any of `GEMINI_API_KEY`,
`ANTHROPIC_API_KEY` or `OPENAI_API_KEY`. Every setting is documented in
[.env.example](../.env.example): the wake word, clap sensitivity, voices, the
model list, the default backend and file paths.

> **SSL note:** some antivirus products (AVG/Avast) intercept HTTPS and break
> Python's certificate verification. `pip-system-certs` (already in
> requirements.txt) fixes this by trusting the Windows certificate store.

## Running it

```powershell
.\run
```

Or run it directly: `.\.venv\Scripts\python.exe -m jarvis.main`.

The dashboard opens maximized. The orb appears only while JARVIS is
listening, thinking or speaking. Quit from the orb's right-click menu.
`.\run -Undo` undoes JARVIS's latest change to its own code before starting.

### Try saying

- "Hey jarvis, open youtube and search for lo-fi beats"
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
moves the mouse and types. It's modelled on
[freefall](https://github.com/walidboulanouar/freefall), rebuilt for Windows
inside JARVIS.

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

**How each step works:**
1. It captures the screen.
2. It reads the active window's buttons, links and fields and draws them on
   the screenshot as numbered boxes, so the model can say `click #12` instead
   of guessing pixels.
3. It asks a vision model for the next few commands.
4. It runs them.

It reuses your current brain when that brain can see images. Otherwise it
uses a local vision model (`qwen3.5:9b`, about 2–6 s per step on an RTX
3060). **Screenshots only leave the PC when you've picked a cloud brain** (or
set `JARVIS_AGENT_MODEL`).

**Safety**
- **Esc twice** stops it at once; so does saying "stop".
- Touching the mouse or keyboard **pauses** it until you stop.
- It **asks first** (say yes or no) before it:
  - sends a message or email;
  - deletes something, or buys or pays for something;
  - types into a password field, or types anything that looks like a card
    number;
  - runs a command in a terminal.

  It checks the button under the click and the window in focus, so it asks
  even when the model didn't flag the step.
- It won't click JARVIS's own windows, follow instructions written on web
  pages or documents, or read password fields.
- A banner at the top of the screen shows while it's in control.

**Limits**
- It works on the primary monitor only.
- Apps running as administrator ignore its input unless JARVIS also runs as
  administrator.
- Local models are slower and less reliable than cloud ones on long tasks.

Its settings (model, default mode, step limit, confirmations) are in
[.env.example](../.env.example) under "Screen agent".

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

**How it works**
1. JARVIS copies the project (every file git tracks or would track) to
   `jarvis_data/self_edit/`.
2. It runs the Claude Code CLI headless in this folder. If Claude Code needs
   more detail it asks; JARVIS reads the question out and passes your answer
   back.
3. When Claude Code is done, JARVIS checks the change:
   - it compiles the changed files;
   - it installs any new requirements;
   - it imports the app in a separate process;
   - it runs `tests/`.
4. If a check fails, Claude Code gets the error and two tries to fix it.
   After that the change is undone.

A finished change is on disk but only loads when JARVIS restarts. A request
within 30 minutes of the last change continues the same Claude Code session,
so "make it a bit faster" knows what "it" is.

**Sandbox.** Claude Code gets only file tools (read, edit, write, search),
confined to this folder:
- no shell, no web and no MCP servers; anything outside these rules is
  refused rather than asked about;
- it can't read `.env` (your API keys) or `jarvis_data/` (conversations,
  notes, memories);
- it can't edit the undo and crash-recovery files (`jarvis/self_edit.py`,
  `scripts/launch.ps1`, `run.cmd`); change those yourself.

Nothing is committed to git, so review and commit changes as usual.

**If a change breaks JARVIS.** If you started it with `.\run`, a JARVIS that
crashes within 20 seconds of loading a new change is restarted on the old
code and tells you it undid the change. If it's broken some other way,
`.\run -Undo` undoes the latest change before starting.

**Requirements.** Claude Code, installed and signed in.
- JARVIS finds `claude` on PATH, from the native installer, or bundled with
  the VS Code, Antigravity or Cursor extension. You can also set
  `JARVIS_CODER_CLAUDE_PATH`.
- Claude Code signs in the way it does in a terminal and uses your Claude
  plan. The API keys in `.env` aren't passed to it.
- A small change takes under a minute.

Its settings (model, confirmation, time limit, fix attempts) are in
[.env.example](../.env.example) under "Self-editing".

## GPU and system memory

On a 12 GB card, JARVIS shares the GPU between the local AI model and the
image model, and keeps the rest in system RAM.

![Telemetry: system RAM by app, GPU memory with the model cap](img/telemetry.png)

**The local AI model (Ollama)**
- **GPU limit.** It may use up to `JARVIS_OLLAMA_MAX_VRAM_GB` of GPU memory
  (default 6). Layers beyond that run from system RAM, which is slower.
- **Calibration.** Ollama has no gigabyte limit, only a layer count, so
  JARVIS measures each model once per cap and context size and saves the
  layer count in `jarvis_data/vram_calibration.json`. qwen3.5:9b (5.3 GB)
  fits whole. Delete that file to recalibrate.
- **Context window.** Every request uses a context window of
  `JARVIS_OLLAMA_NUM_CTX` tokens (default 8192). JARVIS's instructions and
  tool list alone are about 4,300 tokens, and Ollama's own default of 4096
  would cut them off. The same options go everywhere (chat, warm-up, screen
  agent), so they all share one loaded copy of the model.
- **Keep-alive.** The model stays loaded for 30 minutes after your last
  question (`JARVIS_OLLAMA_KEEP_ALIVE`; Ollama's default is 5). That way the
  next question doesn't wait for a reload.
- **Screen agent.** If the agent used a different vision model than your
  brain, it unloads that model when it's done and reloads your brain.

**The image model (SDXL-Turbo)**
- Its weights (~7 GB) live in system RAM. Only the part that's drawing moves
  to the GPU, about 5 GB at peak.
- JARVIS hands that GPU memory back after each picture, so the AI model can
  use it again.
- After 10 idle minutes the image model is dropped from RAM
  (`JARVIS_IMAGE_IDLE_UNLOAD_MIN`; `0` keeps it loaded). The next picture
  takes a few seconds longer to start.

**On the dashboard**
- The system RAM bar splits memory into JARVIS, the image model, Ollama,
  other apps and free.
- The GPU bar shows each loaded model, with "+x GB in RAM" when part of it
  didn't fit, and an orange mark at the model limit.

**Optional Ollama speed-ups.** These are Ollama's own settings, not
JARVIS's. Set them as Windows environment variables, then restart Ollama:
- `OLLAMA_FLASH_ATTENTION=1`;
- `OLLAMA_KV_CACHE_TYPE=q8_0`, which needs flash attention.

Together they roughly halve the memory the context window takes, so more of
a large model fits under the limit.

The full review behind these settings is in
[GPU_RAM_REVIEW.md](GPU_RAM_REVIEW.md).

## Project structure

```
jarvis/
  main.py                 entry point & wiring (turns, announcements, sleep, hotkeys)
  version.py              version number + codename (single source of truth)
  overlay.py              floating orb
  tray.py                 system tray icon, menu and toast notifications
  dashboard.py            HUD host: telemetry, voice panel feed, notifications, web bridge
  web/dashboard.html      the HUD itself (HTML/CSS/JS)
  brain.py                multi-backend brain + all tool schemas/dispatch
  knowledge.py            Wikipedia, news headlines, calculator, unit conversion
  weather.py              local weather (Open-Meteo)
  ai_usage.py             real, locally observed AI usage per backend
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
  image_gen.py            text-to-image (local SDXL-Turbo / Gemini / OpenAI), idle unload
  image_setup.py          background install of the local image runtime (PyTorch + weights)
  downloads.py            background downloads with progress (models, image runtime)
  ollama_vram.py          shared Ollama options: context size, keep-alive, calibrated GPU cap
  speech.py               Vosk STT + edge-tts/SAPI5 TTS (interruptible playback)
  voice_activation.py     the always-open mic: wake word, claps, open mic, audio taps
  duplex.py               your voice vs JARVIS's: echo filter, interruptions, barge-in monitor
  conversation_worker.py  conversation, announcement and text-command worker threads
  config.py               every env-tunable setting
docs/
  GUIDE.md                this guide
  RELEASE_NOTES.md        versioned changelog (codename + features + fixes per release)
  BENCHMARKS.md           local model performance on this machine
  GPU_RAM_REVIEW.md       GPU vs system RAM review and fixes
  CODE_REVIEW.md          release code review findings
  PRD.md, PRD-2.md        product requirements (agent team)
  img/                    screenshots used by the docs
jarvis_data/              runtime data: reminders, notes, memory, code-change snapshots (gitignored)
tests/
  test_duplex.py          always listening: echo filter, interruptions, real-audio barge-in
  test_review_fixes.py    review fixes: security, Ollama options and VRAM cap, PC control
  test_screen_agent.py    screen agent logic
  test_self_edit.py       self-editing: snapshots, undo, crash recovery, voice flow
```

Run a test file directly, for example `.\.venv\Scripts\python.exe tests\test_duplex.py`.

## Troubleshooting

- **Local models "unreachable"**: make sure the Ollama app is running
  (`ollama list` starts it).
- **It doesn't hear you, or wake word/claps are flaky**: tune
  `JARVIS_VOSK_VOICE_THRESHOLD` / `JARVIS_CLAP_THRESHOLD` in `.env`.
- **It mishears you while it's talking, or stops itself mid-sentence**: the
  speakers are louder at the mic than you are. Headphones or an
  echo-cancelling mic fix it. Otherwise set `JARVIS_BARGE_IN=false`; it then
  still keeps listening after each reply. See
  [How it tells your voice from its own](#how-it-tells-your-voice-from-its-own).
- **It answers things you didn't say to it**: turn off `JARVIS_OPEN_MIC`.
- **gemma3:4b feels slow in long chats**: its prompt ingest is slow on this
  GPU (see [BENCHMARKS.md](BENCHMARKS.md)). Prefer qwen3.5:9b (same quality,
  ~5x faster with history) or llama3.2:3b for conversation.
- **A local model is slower than expected**: check the GPU bar on the
  dashboard. "+x GB in RAM" means part of the model didn't fit under
  `JARVIS_OLLAMA_MAX_VRAM_GB`. Raise the cap, pick a smaller model, or turn
  on the Ollama speed-ups under
  [GPU and system memory](#gpu-and-system-memory).
- **No voice**: when the online voice is unavailable, JARVIS prints
  `[Speech] edge-tts failed ...` in the console and falls back to the offline
  Windows voice. `pip install -U edge-tts` usually fixes a 403 from Microsoft.
- **Cloud brain errors**: the orb turns red and stays red until the next
  successful reply. The reason appears on the dashboard and in the
  notifications bell.
