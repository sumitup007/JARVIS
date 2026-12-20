import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("JARVIS_GEMINI_MODEL", "gemini-2.5-flash")

# 127.0.0.1, not "localhost": on Windows "localhost" tries IPv6 first and
# waits ~2 s for it to fail on every new connection, since Ollama listens on
# IPv4 only.
OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434")
OLLAMA_MODEL = os.getenv("JARVIS_OLLAMA_MODEL", "llama3.2:3b")
# Generous default: large local models can take a while to load into memory on
# the first call after Ollama starts (subsequent calls are much faster).
OLLAMA_TIMEOUT_SEC = float(os.getenv("JARVIS_OLLAMA_TIMEOUT", "180"))
# Max GPU memory (GB) one local model may use; layers beyond it run from system
# RAM on the CPU (slower). 0 = no cap. Calibrated once per model (ollama_vram.py).
OLLAMA_MAX_VRAM_GB = float(os.getenv("JARVIS_OLLAMA_MAX_VRAM_GB", "6"))
VRAM_CALIBRATION_PATH = Path(__file__).resolve().parent.parent / "jarvis_data" / "vram_calibration.json"
# Context window (tokens) for every local model request. JARVIS's instructions
# plus its ~40 tool descriptions are ~4,300 tokens on their own — more than
# Ollama's default 4,096, which silently cut most of them off. Chat, warm-up
# and the screen agent all use this one value, so a model is never reloaded
# just to change it, and the VRAM cap above is calibrated for it.
OLLAMA_NUM_CTX = int(os.getenv("JARVIS_OLLAMA_NUM_CTX", "8192"))
# How long Ollama keeps the brain's model loaded after the last question:
# "30m", "2h", or -1 for as long as JARVIS runs. Ollama's own default is 5
# minutes, after which the next question waits for the whole model to reload.
OLLAMA_KEEP_ALIVE = os.getenv("JARVIS_OLLAMA_KEEP_ALIVE", "30m").strip() or "30m"

# Local models offered as switchable backends on the dashboard (all served by
# the local Ollama runtime — each gets its own button).
#
# Every model installed in Ollama is discovered and configured automatically at
# startup. JARVIS_LOCAL_MODELS (comma-separated) pins an explicit order/subset
# first, with any additionally installed models appended; if Ollama is
# unreachable at startup, the well-known set below is used so the dashboard
# still renders sensible (disabled) buttons.
_FALLBACK_LOCAL_MODELS = "llama3.2:3b,llama3.2:1b,qwen2.5:1.5b,gemma3:4b,qwen3.5:9b"


def _discover_local_models() -> list[str]:
    env_models = [
        m.strip() for m in os.getenv("JARVIS_LOCAL_MODELS", "").split(",") if m.strip()
    ]
    installed: list[str] = []
    try:
        import httpx

        # Generous timeout: the very first request after login triggers
        # Ollama's lazy server start, which can take a few seconds. When
        # Ollama isn't installed at all the connection is refused instantly,
        # so this doesn't delay startup on machines without it.
        response = httpx.get(f"{OLLAMA_HOST}/api/tags", timeout=8.0)
        response.raise_for_status()
        installed = [m["name"] for m in response.json().get("models", []) if m.get("name")]
    except Exception:  # noqa: BLE001 — Ollama down/absent must not break startup
        pass

    if env_models:
        return env_models + [m for m in installed if m not in env_models]
    if installed:
        # Stable ordering: the configured default model first, then by name.
        installed.sort(key=lambda m: (m != OLLAMA_MODEL, m.lower()))
        return installed
    return [m.strip() for m in _FALLBACK_LOCAL_MODELS.split(",")]


LOCAL_MODELS = _discover_local_models()

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
ANTHROPIC_MODEL = os.getenv("JARVIS_ANTHROPIC_MODEL", "claude-sonnet-5")

# Regular OpenAI API key, used to actually chat via OpenAI as a brain (separate
# from OPENAI_ADMIN_KEY below, which is only for the usage-stats widget).
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_MODEL = os.getenv("JARVIS_OPENAI_MODEL", "gpt-4o-mini")

# Text-to-image generation: "local" (default — Stable Diffusion on the local
# GPU, free and offline), "gemini", "openai" (paid cloud APIs, opt-in), or
# "auto" (local if available, else Gemini, else OpenAI). Images are saved to
# Pictures/JARVIS.
IMAGE_BACKEND = os.getenv("JARVIS_IMAGE_BACKEND", "local").strip().lower()
LOCAL_IMAGE_MODEL = os.getenv("JARVIS_LOCAL_IMAGE_MODEL", "stabilityai/sdxl-turbo")
LOCAL_IMAGE_STEPS = int(os.getenv("JARVIS_LOCAL_IMAGE_STEPS", "4"))
# The local image model sits in system RAM (~7 GB) between pictures and only
# borrows the GPU while drawing. Unload it after this many idle minutes
# (0 = keep it loaded; the next picture then takes a few seconds longer).
IMAGE_IDLE_UNLOAD_MIN = float(os.getenv("JARVIS_IMAGE_IDLE_UNLOAD_MIN", "10"))
GEMINI_IMAGE_MODEL = os.getenv("JARVIS_GEMINI_IMAGE_MODEL", "gemini-2.5-flash-image")
OPENAI_IMAGE_MODEL = os.getenv("JARVIS_OPENAI_IMAGE_MODEL", "gpt-image-1")

# Which brain answers by default, before you click a different one on the
# dashboard: "ollama", "gemini", "claude", or "openai".
DEFAULT_BACKEND = os.getenv("JARVIS_DEFAULT_BACKEND", "ollama").strip().lower()

# What JARVIS calls you. USER_NAME is how it's written (replies, dashboard);
# USER_NAME_SPOKEN is how the voice says it — an all-caps name would
# otherwise be spelled out letter by letter. USER_TITLES are the forms of
# address it mixes in with your name ("Yes, master?", "Done, sir.").
USER_NAME = os.getenv("JARVIS_USER_NAME", "SUMITUP").strip() or "SUMITUP"
USER_NAME_SPOKEN = os.getenv("JARVIS_USER_NAME_SPOKEN", "Sumit up").strip() or USER_NAME
USER_TITLES = [t.strip() for t in os.getenv("JARVIS_USER_TITLES", "sir,master").split(",") if t.strip()]

# Spoken once a brain's model has finished loading (at startup and whenever
# you switch brains on the dashboard).
READY_PHRASE = os.getenv("JARVIS_READY_PHRASE", f"I am ready for you, {USER_NAME}")

# Screen agent ("take over and ...", see screen_agent.py): a vision model looks
# at the screen and drives the mouse and keyboard.
#   AGENT_MODEL: "auto" (the active brain if it can see images — screenshots
#   only go to a cloud service when you've picked a cloud brain — otherwise
#   the best installed local vision model), or "gemini" / "claude" /
#   "openai" / "ollama/<model>".
#   AGENT_MODE: default for tasks that don't say — "drive" (real mouse and
#   keyboard), "background" (only presses/fills controls via accessibility;
#   the pointer never moves), "dry-run" (plans, does nothing), or "guide"
#   (points at things on screen and tells you what to click).
AGENT_MODEL = os.getenv("JARVIS_AGENT_MODEL", "auto").strip()
AGENT_MODE = os.getenv("JARVIS_AGENT_MODE", "drive").strip().lower()
AGENT_MAX_STEPS = int(os.getenv("JARVIS_AGENT_MAX_STEPS", "30"))
AGENT_IMAGE_WIDTH = int(os.getenv("JARVIS_AGENT_IMAGE_WIDTH", "1280"))
AGENT_LOCAL_IMAGE_WIDTH = int(os.getenv("JARVIS_AGENT_LOCAL_IMAGE_WIDTH", "1024"))
# Ask before sending messages, deleting, buying, entering passwords, or
# running commands. Turning this off is like freefall's Settings > Safety.
AGENT_CONFIRM_RISKY = os.getenv("JARVIS_AGENT_CONFIRM_RISKY", "true").strip().lower() in ("1", "true", "yes", "on")
AGENT_LOCAL_VISION_MODELS = [m.strip() for m in os.getenv(
    "JARVIS_AGENT_LOCAL_VISION_MODELS", "qwen3.5:9b,gemma3:4b").split(",") if m.strip()]

# Self-editing ("change your code so that ...", see coder.py): Claude Code
# edits JARVIS's own source, sandboxed to this folder, then JARVIS checks the
# result and offers to restart into it. "undo that change" reverts it.
#   CODER_CLAUDE_PATH: the claude executable; empty = find it on PATH, from
#   the native installer, or bundled with the VS Code / Antigravity / Cursor
#   extension.
#   CODER_MODEL: "sonnet", "opus", ...; empty = Claude Code's default.
#   CODER_CONFIRM: ask "Shall I go ahead?" before changing anything.
#   CODER_TIMEOUT_MIN: stop (and undo) a change still running after this long.
#   CODER_FIX_ATTEMPTS: rounds Claude Code gets to fix a change that fails the checks.
CODER_CLAUDE_PATH = os.getenv("JARVIS_CODER_CLAUDE_PATH", "").strip().strip('"')
CODER_MODEL = os.getenv("JARVIS_CODER_MODEL", "").strip()
CODER_CONFIRM = os.getenv("JARVIS_CODER_CONFIRM", "true").strip().lower() in ("1", "true", "yes", "on")
CODER_TIMEOUT_MIN = float(os.getenv("JARVIS_CODER_TIMEOUT_MIN", "20"))
CODER_FIX_ATTEMPTS = int(os.getenv("JARVIS_CODER_FIX_ATTEMPTS", "2"))

# Speak replies to commands typed in the dashboard (voice turns always speak).
SPEAK_TYPED_REPLIES = os.getenv("JARVIS_SPEAK_TYPED_REPLIES", "true").strip().lower() in ("1", "true", "yes", "on")

# Clap detection tuning
CLAP_THRESHOLD = float(os.getenv("JARVIS_CLAP_THRESHOLD", "0.15"))
CLAP_COOLDOWN_SEC = float(os.getenv("JARVIS_CLAP_COOLDOWN", "0.35"))
CLAP_WINDOW_SEC = float(os.getenv("JARVIS_CLAP_WINDOW", "1.2"))
CLAPS_REQUIRED = int(os.getenv("JARVIS_CLAPS_REQUIRED", "2"))

WAKE_WORD = os.getenv("JARVIS_WAKE_WORD", "hey jarvis").strip().lower()  # empty disables


def _flag(name: str, default: str) -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


# Always listening (voice_activation.py, duplex.py). The microphone never
# closes: talk over JARVIS to interrupt it ("stop", "wait", or just start
# talking) — it tells your voice from its own by comparing what it hears with
# what it is saying — and after each reply it keeps listening for your next
# sentence, no wake word needed, until you've been quiet for
# CONVERSATION_TIMEOUT seconds. ALWAYS_LISTEN=0 goes back to one question per
# wake word / clap / hotkey, with the mic off while JARVIS talks.
ALWAYS_LISTEN = _flag("JARVIS_ALWAYS_LISTEN", "true")
CONVERSATION_TIMEOUT_SEC = float(os.getenv("JARVIS_CONVERSATION_TIMEOUT", "10"))
# Talking over JARVIS stops it (part of ALWAYS_LISTEN). Turn off if loud
# speakers make it stop itself mid-sentence; headphones never have that problem.
BARGE_IN = _flag("JARVIS_BARGE_IN", "true")
# Open mic: even with no conversation going, anything you say starts one —
# no "hey jarvis" at all. Off by default: JARVIS would also answer phone
# calls, people in the room and the TV.
OPEN_MIC = _flag("JARVIS_OPEN_MIC", "false")

# Offline fallback voice (Windows SAPI5), used only when edge-tts is unreachable.
# Zira matches the default (female) neural voice; "david" for a male one.
TTS_VOICE_HINT = os.getenv("JARVIS_TTS_VOICE", "zira").strip().lower()
TTS_RATE = int(os.getenv("JARVIS_TTS_RATE", "180"))

# Primary TTS: free edge-tts neural voice. Microsoft's "Conversation" voices
# (en-US-AvaMultilingualNeural, -EmmaMultilingualNeural, -AndrewMultilingual-
# Neural, -BrianMultilingualNeural) sound far more natural than the older
# news-reader ones such as en-US-GuyNeural.
EDGE_TTS_VOICE = os.getenv("JARVIS_EDGE_TTS_VOICE", "en-US-AvaMultilingualNeural")
EDGE_TTS_RATE = os.getenv("JARVIS_EDGE_TTS_RATE", "+0%")     # speed, e.g. "+8%" or "-5%"
EDGE_TTS_PITCH = os.getenv("JARVIS_EDGE_TTS_PITCH", "+0Hz")  # e.g. "-3Hz" for slightly deeper
# Short phrases (wake greetings, the ready line, quick replies) are kept as
# audio so they play instantly instead of waiting on the speech service.
TTS_CACHE_DIR = Path(__file__).resolve().parent.parent / "jarvis_data" / "tts_cache"

# Offline speech-to-text (Vosk)
VOSK_MODEL_PATH = Path(
    os.getenv(
        "JARVIS_VOSK_MODEL_PATH",
        str(Path(__file__).resolve().parent / "models" / "vosk-model-small-en-us-0.15"),
    )
)
VOSK_SAMPLE_RATE = int(os.getenv("JARVIS_VOSK_SAMPLE_RATE", "16000"))
VOSK_VOICE_THRESHOLD = int(os.getenv("JARVIS_VOSK_VOICE_THRESHOLD", "150"))
VOSK_LISTEN_TIMEOUT_SEC = float(os.getenv("JARVIS_VOSK_LISTEN_TIMEOUT", "8.0"))
VOSK_SILENCE_TIMEOUT_SEC = float(os.getenv("JARVIS_VOSK_SILENCE_TIMEOUT", "1.5"))

# Dashboard: folder to scan for the "recent projects" widget
PROJECTS_ROOT = os.getenv("JARVIS_PROJECTS_ROOT", str(Path.home() / "code"))

# Voice reminders & timers: JSON file where pending reminders persist across
# restarts (directory is created on first save).
REMINDERS_PATH = Path(
    os.getenv(
        "JARVIS_REMINDERS_PATH",
        str(Path(__file__).resolve().parent.parent / "jarvis_data" / "reminders.json"),
    )
)

# Voice notes: plain-text file where timestamped "take a note ..." lines are
# appended (directory is created on first save).
NOTES_PATH = Path(
    os.getenv(
        "JARVIS_NOTES_PATH",
        str(Path(__file__).resolve().parent.parent / "jarvis_data" / "notes.txt"),
    )
)

# Persistent memory: JSONL log of past conversation turns (rehydrated on
# startup) and a JSON fact store ("remember that ..."), both local files
# (directories are created on first save).
HISTORY_LOG_PATH = Path(
    os.getenv(
        "JARVIS_HISTORY_LOG_PATH",
        str(Path(__file__).resolve().parent.parent / "jarvis_data" / "history.jsonl"),
    )
)
FACTS_PATH = Path(
    os.getenv(
        "JARVIS_FACTS_PATH",
        str(Path(__file__).resolve().parent.parent / "jarvis_data" / "facts.json"),
    )
)
# Cap on stored facts (remember_fact warns instead of storing when full) and on
# the size of the fact block injected into the system prompt, so it can't blow
# the context window on small local models.
MAX_FACTS = int(os.getenv("JARVIS_MAX_FACTS", "50"))
MEMORY_BLOCK_MAX_CHARS = int(os.getenv("JARVIS_MEMORY_BLOCK_MAX_CHARS", "1500"))

# Dashboard: optional OpenAI Admin key (sk-admin-...), used ONLY to display real
# org-wide usage as a secondary figure on the OpenAI card (separate from the
# regular OPENAI_API_KEY above, which is what JARVIS chats through).
OPENAI_ADMIN_KEY = os.getenv("OPENAI_ADMIN_KEY", "")

# Dashboard: weather widget. Location is guessed from your public IP (free,
# no key). Units: "fahrenheit" or "celsius".
WEATHER_UNITS = os.getenv("JARVIS_WEATHER_UNITS", "fahrenheit").strip().lower()

# News headlines: comma-separated RSS/Atom feed URLs. Empty = the built-in
# defaults in jarvis/knowledge.py (BBC News + Ars Technica).
NEWS_FEEDS = tuple(
    u.strip() for u in os.getenv("JARVIS_NEWS_FEEDS", "").split(",") if u.strip()
)

# System-tray toast notifications (fired reminders + backend/tool errors). On
# by default; set JARVIS_TOASTS=0 to silence the native balloons.
TOASTS_ENABLED = os.getenv("JARVIS_TOASTS", "1").strip().lower() not in (
    "0", "false", "no", "off", "",
)
