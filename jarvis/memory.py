"""Persistent memory (P2): conversation history log + fact store.

Two local files, no cloud storage:

- config.HISTORY_LOG_PATH — JSONL, one {ts, backend, user, assistant} object
  per line, appended after every successful turn and rehydrated into the
  brain's plain-text history on startup.
- config.FACTS_PATH — JSON list of {ts, text} facts, stored only on explicit
  "remember ..." and injected into the system prompt of every backend request
  via memory_prompt_block().

Tool-facing functions return a short plain-English sentence (spoken aloud by
TTS) and never raise — errors come back as sentences too, matching the
system_control.py pattern. The history helpers also never raise; failures
degrade to a no-op / empty list so a corrupt file can't take down a turn.

Config attributes are read at call time (not import time) so paths and caps
can be repointed in tests.
"""

import json
from datetime import datetime

from . import config

# Tail-reading bounds for the history log: the file grows forever, so only the
# last chunk is read. 64 KiB comfortably covers ~200 recent JSONL lines.
_TAIL_BYTES = 64 * 1024
_MAX_TAIL_LINES = 200


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


# -- conversation history log (JSONL) -----------------------------------------

def append_turn(user_text: str, assistant_text: str, backend: str) -> None:
    """Append one finished turn to the history log. Never raises."""
    try:
        path = config.HISTORY_LOG_PATH
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "ts": _now(),
            "backend": backend,
            "user": user_text,
            "assistant": assistant_text,
        }
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001 — history is best-effort, never break a turn
        pass


def load_recent_turns(max_turns: int) -> list[dict]:
    """Return the last `max_turns` turns as [{"role", "text"}, ...] pairs.

    Each logged turn expands to a user entry followed by an assistant entry,
    oldest first — the same shape as Brain._plain_history. Reads only the tail
    of the file, so a large log stays cheap. Never raises; returns [] on any
    problem.
    """
    try:
        path = config.HISTORY_LOG_PATH
        if max_turns <= 0 or not path.is_file():
            return []
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - _TAIL_BYTES))
            tail = f.read().decode("utf-8", errors="replace")
        lines = tail.splitlines()
        if size > _TAIL_BYTES and lines:
            lines = lines[1:]  # first line was likely cut mid-record
        records = []
        for line in lines[-_MAX_TAIL_LINES:]:
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue  # skip corrupt lines rather than fail the load
            if isinstance(rec, dict) and "user" in rec and "assistant" in rec:
                records.append(rec)
        history: list[dict] = []
        for rec in records[-max_turns:]:
            history.append({"role": "user", "text": str(rec["user"])})
            history.append({"role": "assistant", "text": str(rec["assistant"])})
        return history
    except Exception:  # noqa: BLE001
        return []


# -- fact store (JSON) ---------------------------------------------------------

def _load_facts() -> list[dict]:
    try:
        with open(config.FACTS_PATH, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            return [x for x in data if isinstance(x, dict) and x.get("text")]
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass
    return []


def _save_facts(facts: list[dict]) -> None:
    path = config.FACTS_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(facts, f, ensure_ascii=False, indent=2)


def remember_fact(fact: str) -> str:
    try:
        text = (fact or "").strip()
        if not text:
            return "Tell me what you'd like me to remember."
        facts = _load_facts()
        if any(f["text"].strip().lower() == text.lower() for f in facts):
            return "I already remember that."
        if len(facts) >= config.MAX_FACTS:
            return (
                f"My memory is full — I already hold {config.MAX_FACTS} facts. "
                "Ask me to forget something first."
            )
        facts.append({"ts": _now(), "text": text})
        _save_facts(facts)
        return f"Noted. I'll remember that {text}."
    except Exception as exc:  # noqa: BLE001
        return f"I couldn't store that: {exc}"


def forget_fact(query: str) -> str:
    try:
        needle = (query or "").strip().lower()
        if not needle:
            return "Tell me which memory to forget."
        facts = _load_facts()
        matches = [f for f in facts if needle in f["text"].lower()]
        if not matches:
            return f"I don't have anything matching '{query}' in memory."
        if len(matches) > 1:
            listing = "; ".join(f"'{f['text']}'" for f in matches)
            return (
                f"I remember {len(matches)} things matching '{query}': {listing}. "
                "Which one should I forget?"
            )
        facts.remove(matches[0])
        _save_facts(facts)
        return f"Forgotten: {matches[0]['text']}."
    except Exception as exc:  # noqa: BLE001
        return f"I couldn't forget that: {exc}"


def list_facts() -> str:
    try:
        facts = _load_facts()
        if not facts:
            return "I don't have any facts stored yet."
        listing = "; ".join(f["text"] for f in facts)
        count = "one thing" if len(facts) == 1 else f"{len(facts)} things"
        return f"I remember {count}: {listing}."
    except Exception as exc:  # noqa: BLE001
        return f"I couldn't read my memory: {exc}"


def wipe_all() -> str:
    """Delete both the history log and the fact store. Explicit-request only."""
    try:
        removed = False
        for path in (config.HISTORY_LOG_PATH, config.FACTS_PATH):
            try:
                path.unlink()
                removed = True
            except FileNotFoundError:
                pass
        if not removed:
            return f"My memory was already empty, {config.USER_NAME}."
        return "Memory wiped — conversation history and all stored facts are gone."
    except Exception as exc:  # noqa: BLE001
        return f"I couldn't wipe my memory: {exc}"


# -- system-prompt injection -----------------------------------------------------

def memory_prompt_block() -> str:
    """Bounded fact block for the system prompt; "" when nothing is stored.

    Capped at config.MEMORY_BLOCK_MAX_CHARS so it can never blow the context
    window on small local models — when over budget, the OLDEST facts are
    dropped first until the block fits.
    """
    try:
        facts = _load_facts()
        header = "Known facts about the user (told to you earlier):"
        while facts:
            block = "\n".join([header] + [f"- {f['text']}" for f in facts])
            if len(block) <= config.MEMORY_BLOCK_MAX_CHARS:
                return block
            facts = facts[1:]  # drop oldest first
        return ""
    except Exception:  # noqa: BLE001
        return ""
