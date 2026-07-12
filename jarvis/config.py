import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("JARVIS_GEMINI_MODEL", "gemini-2.5-flash")

OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://localhost:11434")
OLLAMA_MODEL = os.getenv("JARVIS_OLLAMA_MODEL", "llama3.2:3b")
# Generous default: large local models can take a while to load into memory on
# the first call after Ollama starts (subsequent calls are much faster).
OLLAMA_TIMEOUT_SEC = float(os.getenv("JARVIS_OLLAMA_TIMEOUT", "180"))

# Local models offered as switchable backends on the dashboard (all served by
# the local Ollama runtime — each gets its own button). Comma-separated.
LOCAL_MODELS = [
    m.strip()
    for m in os.getenv(
        "JARVIS_LOCAL_MODELS",
        "llama3.2:3b,llama3.2:1b,qwen2.5:1.5b,gemma3:4b",
    ).split(",")
    if m.strip()
]

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
ANTHROPIC_MODEL = os.getenv("JARVIS_ANTHROPIC_MODEL", "claude-sonnet-5")

# Regular OpenAI API key, used to actually chat via OpenAI as a brain (separate
# from OPENAI_ADMIN_KEY below, which is only for the usage-stats widget).
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_MODEL = os.getenv("JARVIS_OPENAI_MODEL", "gpt-4o-mini")

# Which brain answers by default, before you click a different one on the
# dashboard: "ollama", "gemini", "claude", or "openai".
DEFAULT_BACKEND = os.getenv("JARVIS_DEFAULT_BACKEND", "ollama").strip().lower()

# Clap detection tuning
CLAP_THRESHOLD = float(os.getenv("JARVIS_CLAP_THRESHOLD", "0.15"))
CLAP_COOLDOWN_SEC = float(os.getenv("JARVIS_CLAP_COOLDOWN", "0.35"))
CLAP_WINDOW_SEC = float(os.getenv("JARVIS_CLAP_WINDOW", "1.2"))
CLAPS_REQUIRED = int(os.getenv("JARVIS_CLAPS_REQUIRED", "2"))

WAKE_WORD = os.getenv("JARVIS_WAKE_WORD", "hey jarvis").strip().lower()  # empty disables

TTS_VOICE_HINT = os.getenv("JARVIS_TTS_VOICE", "").strip().lower()  # e.g. "david", "zira"
TTS_RATE = int(os.getenv("JARVIS_TTS_RATE", "180"))

# Primary TTS: free edge-tts neural voice (natural-sounding English by default)
EDGE_TTS_VOICE = os.getenv("JARVIS_EDGE_TTS_VOICE", "en-US-GuyNeural")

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
