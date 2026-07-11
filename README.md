# JARVIS

A desktop take on Tony Stark's JARVIS: a small glowing orb that floats in the
top-right corner of your screen, always listening. Talk to it, clap twice, or
just click it — it can chat, control a browser for you, and show you a live
system performance HUD.

## Features

- **Floating orb overlay** — always-on-top, draggable, glows a different
  color depending on state (idle / listening / thinking / speaking / error).
- **Three ways to activate it**: click the orb, clap twice, or say
  **"hey jarvis"** at any time — all offline, no cloud wake-word service.
- **Offline speech-to-text** via [Vosk](https://alphacephei.com/vosk/) — your
  voice never leaves your machine to be transcribed.
- **Natural voice replies** via a free [edge-tts](https://github.com/rany2/edge-tts)
  neural voice, with an automatic offline fallback to Windows' built-in SAPI5
  voice if there's no internet.
- **Conversational brain**: [Gemini](https://aistudio.google.com/apikey)
  (free tier) by default, with automatic fallback to a local
  [Ollama](https://ollama.com) model if Gemini is unset or unreachable. When
  it falls back to the local model, the orb flashes green/red so you know
  you're on the offline brain.
- **Browser control**: JARVIS can open sites, search, navigate, scroll,
  click things, fill in forms, and read page content in a dedicated
  automated Chrome window (via Playwright) — just ask.
- **System Performance dashboard**: a HUD panel showing live CPU, memory,
  disk, network, battery, and uptime. Opens automatically on launch, and
  you can ask for it any time ("hey jarvis, how's my system performance").
- **Auto follow-up listening**: if JARVIS's reply ends in a question, it
  keeps listening for your answer without needing the wake word again.
- **Error stays visible**: if a request fails, the orb turns red and stays
  red until the next request actually succeeds.

## Prerequisites

- Windows 10/11 with a working microphone and speakers.
- [Python 3.10+](https://www.python.org/downloads/) (tested on 3.14).
- A free [Gemini API key](https://aistudio.google.com/apikey) (optional but
  recommended — without it, JARVIS needs a local Ollama model instead).

## Setup

Run these from the project root (`First project/`), in PowerShell.

### 1. Create a virtual environment and install dependencies

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 2. Install the Playwright browser (for browser control)

```powershell
.\.venv\Scripts\python.exe -m playwright install chromium
```

### 3. Download the offline speech-to-text model

JARVIS uses a small [Vosk](https://alphacephei.com/vosk/models) English
model for offline speech recognition. Download and unzip it into
`jarvis/models/`:

```powershell
$modelsDir = "jarvis\models"
New-Item -ItemType Directory -Force -Path $modelsDir | Out-Null
$zipPath = Join-Path $modelsDir "vosk-model-small-en-us-0.15.zip"
Invoke-WebRequest -Uri "https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip" -OutFile $zipPath
Expand-Archive -Path $zipPath -DestinationPath $modelsDir -Force
Remove-Item $zipPath
```

You should end up with `jarvis/models/vosk-model-small-en-us-0.15/`.

### 4. Configure your `.env`

Copy the example file and fill in your Gemini key:

```powershell
Copy-Item .env.example .env
```

Then open `.env` and set:

```
GEMINI_API_KEY=your-key-from-https://aistudio.google.com/apikey
```

Don't want to use Gemini? Leave the key blank and instead
[install Ollama](https://ollama.com), run `ollama pull llama3.2`, and make
sure the Ollama app/service is running before you start JARVIS — it'll be
used automatically as the brain.

All other settings (clap sensitivity, wake word, voice, timeouts) are
optional and documented with defaults in `.env.example`.

### 5. (If replies fail with an SSL error) trust your system's certificates

Some antivirus tools (e.g. AVG/Avast Web Shield) intercept HTTPS traffic with
their own certificate, which Python doesn't trust by default. If you see
`CERTIFICATE_VERIFY_FAILED` errors, install:

```powershell
.\.venv\Scripts\python.exe -m pip install pip-system-certs
```

This is already listed in `requirements.txt`, so a normal install from step 1
should cover it — this step is only needed if you skipped that or still hit
SSL errors.

## Running it

```powershell
.\.venv\Scripts\python.exe -m jarvis.main
```

A glowing orb appears in the top-right corner of your screen, and the System
Performance dashboard opens alongside it. Leave the terminal window open —
closing it stops JARVIS. Closing the dashboard window does **not** quit
JARVIS; only "Quit JARVIS" from the orb's right-click menu does.

### Using it

- **Click the orb**, **clap twice**, or say **"hey jarvis"** to start talking.
- Ask it anything — general conversation, or things like:
  - *"Open YouTube"* / *"Search for the weather in Boston"*
  - *"Go back"* / *"Scroll down"* / *"Click sign in"*
  - *"How's my system performance?"*
- **Right-click the orb** for a menu: reopen the System Performance
  dashboard, snap the orb back to the top-right corner, or quit JARVIS.
- If a request fails, the orb turns **red** and stays red until the next
  request succeeds.
- If JARVIS falls back to a local Ollama model (because Gemini is
  unavailable), the orb **flashes green/red** while it speaks.

## Configuration reference

See `.env.example` for the full list of tunable environment variables,
including:

| Variable | Purpose |
|---|---|
| `GEMINI_API_KEY` | Your free Gemini API key (primary brain) |
| `OLLAMA_HOST` / `JARVIS_OLLAMA_MODEL` | Local fallback brain |
| `JARVIS_WAKE_WORD` | Wake phrase (default `hey jarvis`, empty disables) |
| `JARVIS_CLAP_THRESHOLD` / `_COOLDOWN` / `_WINDOW` / `_REQUIRED` | Clap detection tuning |
| `JARVIS_EDGE_TTS_VOICE` | Primary voice (edge-tts voice name) |
| `JARVIS_TTS_VOICE` / `JARVIS_TTS_RATE` | Offline SAPI5 fallback voice |
| `JARVIS_VOSK_*` | Offline speech-to-text model path and timing |

## Troubleshooting

- **No sound / mic not detected**: check Windows sound settings for a
  default input/output device; JARVIS uses whatever Windows has set as
  default.
- **Wake word or clap not triggering**: adjust `JARVIS_CLAP_THRESHOLD` or
  `JARVIS_VOSK_VOICE_THRESHOLD` in `.env` — mic sensitivity varies a lot by
  hardware.
- **"Vosk model not found"**: re-check step 3 — the folder
  `jarvis/models/vosk-model-small-en-us-0.15` must exist.
- **Gemini errors / rate limits**: the free tier has fairly low
  requests-per-minute limits; JARVIS will automatically fall back to Ollama
  if configured, otherwise it'll report the error and turn the orb red.
- **Browser control doesn't do anything**: the first browser command opens a
  dedicated, automation-only Chrome window (separate from your normal
  browser, no saved logins) — give it a few seconds to launch.

## Project structure

```
jarvis/
  main.py               entry point, wires everything together
  overlay.py             floating orb widget
  dashboard.py            System Performance HUD window
  voice_activation.py    clap + wake-word detection (shared mic stream)
  conversation_worker.py  listen -> think -> speak turn, off the UI thread
  speech.py                Vosk STT + edge-tts/SAPI5 TTS
  brain.py                  Gemini (with tool-use) + Ollama fallback
  browser_control.py       Playwright-driven browser actions
  config.py                  all environment variable settings
  models/                    Vosk speech model (downloaded, not in git)
requirements.txt
.env.example
```
