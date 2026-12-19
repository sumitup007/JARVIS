"""Background downloads with live progress: Ollama models and the local
image-generation runtime (see image_setup.py).

JARVIS stays fully usable while these run — each task has its own daemon
thread — and the dashboard draws a progress bar per task from snapshot().
Asking for something that's still downloading gets a "still downloading,
N%" reply instead of an error.

Threading: a task's worker thread only mutates that task, under the manager
lock; readers take snapshots. Listeners are called on the worker thread, so
main.py hops them onto the Qt main thread with a signal before touching UI.
"""

import json
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

import httpx

from . import config

KEEP_DONE_SEC = 20         # a finished bar lingers briefly so it visibly completes
KEEP_FAILED_SEC = 30 * 60  # failures stay (with Retry) until retried or dismissed


@dataclass
class _Task:
    id: str
    label: str
    kind: str                  # "model" (Ollama) | "image" (image runtime)
    runner: Callable           # runner(progress); raises on failure
    stage: str = "Starting"
    done: float = 0.0          # bytes, current stage
    total: float = 0.0         # bytes, current stage; 0 = unknown (indeterminate bar)
    status: str = "running"    # running | done | failed
    error: str = ""
    started: float = field(default_factory=time.time)
    finished: float = 0.0
    rate: float = 0.0          # bytes/s, smoothed
    mark_t: float = 0.0
    mark_done: float = 0.0


class Progress:
    """Handle a task runner uses to report what it's doing."""

    def __init__(self, manager: "DownloadManager", task: _Task) -> None:
        self._m = manager
        self._t = task

    def stage(self, text: str) -> None:
        """Start a new stage: resets the bar (indeterminate until update())."""
        with self._m._lock:
            t = self._t
            t.stage, t.done, t.total, t.rate, t.mark_t, t.mark_done = text, 0.0, 0.0, 0.0, 0.0, 0.0

    def note(self, text: str) -> None:
        """Change the stage text without resetting the bar."""
        with self._m._lock:
            self._t.stage = text

    def update(self, done: float, total: float = 0.0) -> None:
        now = time.time()
        with self._m._lock:
            t = self._t
            if done < t.mark_done or not t.mark_t:  # new file / first sample
                t.mark_t, t.mark_done = now, done
            elif now - t.mark_t >= 1.0:
                inst = (done - t.mark_done) / (now - t.mark_t)
                t.rate = inst if not t.rate else 0.7 * t.rate + 0.3 * inst
                t.mark_t, t.mark_done = now, done
            t.done = done
            if total:
                t.total = total


class DownloadManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tasks: dict[str, _Task] = {}
        self._listeners: list[Callable[[dict], None]] = []

    def add_listener(self, fn: Callable[[dict], None]) -> None:
        """fn(task_info) after a task finishes or fails — called on the worker thread."""
        self._listeners.append(fn)

    def start(self, task_id: str, label: str, kind: str, runner: Callable) -> bool:
        """Run `runner` in the background. False if that task is already running."""
        with self._lock:
            existing = self._tasks.get(task_id)
            if existing is not None and existing.status == "running":
                return False
            task = _Task(task_id, label, kind, runner)
            self._tasks[task_id] = task
        threading.Thread(target=self._run, args=(task,), daemon=True,
                         name=f"download:{task_id}").start()
        print(f"[Downloads] started: {label}")
        return True

    def retry(self, task_id: str) -> bool:
        with self._lock:
            task = self._tasks.get(task_id)
        if task is None or task.status != "failed":
            return False
        return self.start(task.id, task.label, task.kind, task.runner)

    def dismiss(self, task_id: str) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is not None and task.status != "running":
                del self._tasks[task_id]

    def active(self, task_id: str) -> dict | None:
        """Info for `task_id` if it's currently running, else None."""
        with self._lock:
            task = self._tasks.get(task_id)
            return self._info(task) if task is not None and task.status == "running" else None

    def snapshot(self) -> list[dict]:
        """Tasks for the dashboard: running, recently finished, and failed."""
        now = time.time()
        with self._lock:
            for task_id, t in list(self._tasks.items()):
                keep = KEEP_DONE_SEC if t.status == "done" else KEEP_FAILED_SEC
                if t.status != "running" and now - t.finished > keep:
                    del self._tasks[task_id]
            return [self._info(t) for t in self._tasks.values()]

    def _run(self, task: _Task) -> None:
        try:
            task.runner(Progress(self, task))
            with self._lock:
                task.status, task.stage = "done", "Complete"
                if task.total:
                    task.done = task.total
        except Exception as exc:  # noqa: BLE001 — surfaced on the dashboard
            with self._lock:
                task.status, task.error = "failed", (str(exc) or type(exc).__name__)[:300]
        task.finished = time.time()
        info = self._info(task)
        print(f"[Downloads] {task.status}: {task.label}" + (f" — {task.error}" if task.error else ""))
        for fn in list(self._listeners):
            try:
                fn(info)
            except Exception as exc:  # noqa: BLE001
                print(f"[Downloads] listener error: {exc}")

    @staticmethod
    def _info(t: _Task) -> dict:
        pct = round(100 * t.done / t.total, 1) if t.total else None
        # The smoothed rate decays toward zero while a transfer stalls (or
        # Ollama verifies at 100%): only estimate time left from a real rate,
        # and never show absurd multi-day figures.
        eta = (t.total - t.done) / t.rate if (t.total and t.rate >= 50_000) else None
        if eta is not None and eta > 2 * 86400:
            eta = None
        return {
            "id": t.id, "label": t.label, "kind": t.kind, "stage": t.stage,
            "status": t.status, "error": t.error, "done": t.done, "total": t.total,
            "pct": pct, "rate": t.rate, "eta": eta,
        }


manager = DownloadManager()


def describe(info: dict) -> str:
    """'42 percent done, about 3 minutes left' — for spoken replies."""
    if info.get("pct") is None:
        return info.get("stage", "in progress").lower()
    text = f"{info['pct']:.0f} percent done"
    eta = info.get("eta")
    if eta:
        minutes = round(eta / 60)
        text += (f", about {minutes} minute{'s' if minutes != 1 else ''} left"
                 if minutes >= 1 else ", less than a minute left")
    return text


# -- Ollama models ------------------------------------------------------------

_installed: tuple[float, set[str] | None] = (0.0, None)


def installed_models(max_age: float = 30.0) -> set[str] | None:
    """Names of models Ollama has pulled, or None if Ollama is unreachable.
    Cached (the dashboard asks every second); invalidated when a pull ends."""
    global _installed
    stamp, names = _installed
    if time.time() - stamp < max_age:
        return names
    try:
        response = httpx.get(f"{config.OLLAMA_HOST}/api/tags", timeout=2.0)
        response.raise_for_status()
        names = {m["name"] for m in response.json().get("models", []) if m.get("name")}
    except Exception:  # noqa: BLE001
        names = None
    _installed = (time.time(), names)
    return names


def peek_installed_models() -> tuple[set[str] | None, float]:
    """(names, age in seconds) from the cache — never touches the network,
    so the dashboard's UI tick can call it. Age is infinite if never fetched
    or invalidated."""
    stamp, names = _installed
    return names, (time.time() - stamp) if stamp else float("inf")


def invalidate_installed() -> None:
    """Force a refresh on next use, keeping the last list visible meanwhile."""
    global _installed
    _installed = (0.0, _installed[1])


def canonical_model(name: str) -> str:
    """Ollama lists untagged pulls as 'name:latest'."""
    name = name.strip().lower()
    return name if ":" in name else f"{name}:latest"


def model_task_id(model: str) -> str:
    return f"model:{canonical_model(model)}"


def pull_model(model: str) -> bool:
    """Start downloading an Ollama model in the background. False if it's
    already downloading."""
    model = canonical_model(model)
    return manager.start(model_task_id(model), model, "model", lambda p: _pull(model, p))


def _pull(model: str, progress: Progress) -> None:
    progress.stage("Contacting the Ollama registry")
    layers: dict[str, tuple[float, float]] = {}
    with httpx.stream(
        "POST", f"{config.OLLAMA_HOST}/api/pull",
        json={"model": model, "stream": True},
        timeout=httpx.Timeout(30.0, read=900.0),
    ) as response:
        if response.status_code >= 400:
            response.read()
            raise RuntimeError(_ollama_error(response.text) or f"HTTP {response.status_code}")
        for line in response.iter_lines():
            if not line.strip():
                continue
            msg = json.loads(line)
            if msg.get("error"):
                raise RuntimeError(_ollama_error(msg["error"]))
            status = msg.get("status", "")
            if msg.get("digest") and msg.get("total"):
                layers[msg["digest"]] = (float(msg.get("completed") or 0), float(msg["total"]))
                progress.note("Downloading")
                progress.update(sum(c for c, _ in layers.values()), sum(t for _, t in layers.values()))
            elif status and not status.startswith("pulling"):
                progress.note(status[:1].upper() + status[1:])  # verifying / writing manifest
            if status == "success":
                break
        else:
            raise RuntimeError("the download stopped before Ollama reported success")
    invalidate_installed()


def _ollama_error(text: str) -> str:
    text = text.strip()
    try:
        text = json.loads(text).get("error", text)
    except (ValueError, AttributeError):
        pass
    if "file does not exist" in text or "not found" in text:
        return "no such model in the Ollama library (check the name at ollama.com/library)"
    return text[:200]


# "download model qwen3:4b", "pull llama3.2:1b", "install the model gemma3:4b".
# Requires the word "model" or an explicit name:tag so ordinary requests
# ("download the report", "get the weather") never match.
_NAME = r"[a-z0-9](?:[\w.\-/]*\w)?"  # must end on a letter/digit, so a
_TAG = r"\w(?:[\w.\-]*\w)?"           # sentence's final "." isn't swallowed
_DOWNLOAD_RE = re.compile(
    r"^\s*(?:(?:hey\s+)?jarvis[,\s]+)?(?:please\s+|can you\s+|could you\s+)?"
    r"(?:download|pull|install|get)\s+(?:me\s+)?(?:the\s+)?"
    rf"(?:(?:ollama\s+|local\s+|llm\s+|ai\s+)?model\s+(?P<a>{_NAME}(?::{_TAG})?)"
    rf"|(?P<b>{_NAME}:{_TAG})(?:\s+model)?)"
    r"[\s.!?]*$",
    re.IGNORECASE,
)


def match_download_request(text: str) -> str | None:
    m = _DOWNLOAD_RE.match(text or "")
    if not m:
        return None
    return canonical_model(m.group("a") or m.group("b"))
