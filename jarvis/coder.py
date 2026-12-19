"""Change JARVIS's own code by voice, with Claude Code doing the editing.

"Change your code so the wake word is hey friday" -> JARVIS asks you to
confirm, snapshots the project (self_edit.py), and runs the Claude Code CLI
headless in this repository, sandboxed:
  - only the file tools (Read, Edit, Write, Glob, Grep), confined to the
    project folder (--restricted); no shell, no web, no MCP servers
  - .env (API keys) and jarvis_data/ (conversations, notes, memories) can't
    be read, and the undo / crash-recovery files can't be edited
  - permission mode dontAsk: anything else is refused; nobody is prompted

When Claude Code finishes, JARVIS byte-compiles the changed files, installs
requirements.txt if it changed, imports the app in a fresh process and runs
tests/. A failure goes back to the same Claude Code session to fix
(CODER_FIX_ATTEMPTS times); if it still fails, the change is rolled back. A
good change is on disk but not loaded: JARVIS offers to restart, and "undo
that change" puts the snapshot back.

Everything runs on a worker thread; events go to listeners (main.py), like
screen_agent.py: started, activity, ask, done, failed, stopped, restart, show.
"""

from __future__ import annotations

import glob
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import config, self_edit
from .screen_agent import match_answer

FILE_TOOLS = ("Read", "Edit", "Write", "Glob", "Grep")
# Permission rules, with paths relative to the project folder.
DENY_RULES = (
    "Read(./.env)", "Edit(./.env)",                       # API keys
    "Read(./jarvis_data/**)", "Edit(./jarvis_data/**)",   # conversations, notes, memories, snapshots
    *(f"Edit(./{path})" for path in self_edit.LOCKED),    # the undo and crash-recovery path
)
PENDING_TTL_SEC = 90         # how long a question JARVIS asked stays open
FOLLOW_UP_SEC = 30 * 60      # a request this soon after the last change continues its session
CHECK_TIMEOUT_SEC = 240
PIP_TIMEOUT_SEC = 900
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
EXTENSION_DIRS = (".antigravity-ide", ".antigravity", ".vscode", ".vscode-insiders", ".cursor", ".windsurf")

NOT_FOUND = ("I need Claude Code to change my code, and I can't find it. Install Claude Code, "
             "or set JARVIS_CODER_CLAUDE_PATH in the .env file to where claude.exe is.")
TOO_OLD = "My copy of Claude Code is too old to edit my code safely. Update it, then ask me again."

FIX_PROMPT = (
    "JARVIS checked your change and this failed:\n\n{report}\n\n"
    "Fix the problem. Then end, as before, with a short spoken summary of the whole change, "
    "not just the fix."
)


def _instructions() -> str:
    user = config.USER_NAME
    return f"""You are working on JARVIS, a Windows desktop voice assistant written in Python (PyQt6), and this repository is JARVIS's own source code. JARVIS started you because its user, {user}, asked it out loud to change its own code. Their words came through speech recognition, so expect misheard words and read them sensibly.

How to work:
- Read the relevant code first. README.md describes the features; jarvis/config.py holds the settings.
- Make the smallest change that fully does what was asked, in the style of the surrounding code. Don't refactor, reformat or tidy anything else.
- New settings go in jarvis/config.py (read from environment variables) and are documented in .env.example. Never read or edit .env: it holds {user}'s API keys.
- If you need a new Python package, add it to requirements.txt; JARVIS installs it.
- If you change something {user} will notice, update README.md to match.
- You can't run commands. When you finish, JARVIS compiles the changed files, imports the app and runs the tests in tests/, and sends you the output if anything fails.
- Don't edit {", ".join(self_edit.LOCKED)}: they are JARVIS's undo and crash-recovery path, and are locked.
- If the request is unclear, unsafe or can't be done, change nothing and ask one short question instead.

Your final message is read aloud to {user} by text-to-speech: one to three short, plain sentences saying what you changed and anything they need to know. No markdown, code, file paths or lists."""


class CoderError(RuntimeError):
    """A code change failed; the message is safe to speak."""


class _Cancelled(Exception):
    pass


class _SessionGone(Exception):
    """The Claude Code session to continue no longer exists."""


def _first_prompt(request: str) -> str:
    return f'{config.USER_NAME} said: "{request}"'


# -- finding and running Claude Code ------------------------------------------------------

def _version_key(path: str) -> tuple[int, ...]:
    m = re.search(r"claude-code-(\d+)\.(\d+)\.(\d+)", path)
    return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)


def find_claude() -> str | None:
    """The claude executable: JARVIS_CODER_CLAUDE_PATH, PATH, the native
    installer, or the newest copy bundled with an editor extension."""
    if config.CODER_CLAUDE_PATH:
        return config.CODER_CLAUDE_PATH if Path(config.CODER_CLAUDE_PATH).is_file() else None
    found = shutil.which("claude")
    if found:
        return found
    home = Path.home()
    exe = "claude.exe" if sys.platform == "win32" else "claude"
    if (home / ".local" / "bin" / exe).is_file():
        return str(home / ".local" / "bin" / exe)
    bundled = []
    for editor in EXTENSION_DIRS:
        bundled += glob.glob(str(home / editor / "extensions" / "anthropic.claude-code-*"
                                 / "resources" / "native-binary" / exe))
    return max(bundled, key=_version_key) if bundled else None


_help_cache: dict[str, str] = {}


def _cli_help(exe: str) -> str:
    if exe not in _help_cache:
        try:
            out = subprocess.run([exe, "--help"], capture_output=True, timeout=30, env=_child_env(),
                                 creationflags=NO_WINDOW).stdout
            _help_cache[exe] = out.decode("utf-8", "replace")
        except (OSError, subprocess.SubprocessError):
            return ""
    return _help_cache[exe]


def _claude_problem() -> str | None:
    """Why Claude Code can't be used for a change right now, or None."""
    exe = find_claude()
    if exe is None:
        return NOT_FOUND
    help_text = _cli_help(exe)
    if not help_text:
        return "I found Claude Code, but it wouldn't start. Try running claude in a terminal."
    if "--restricted" not in help_text:  # the sandbox this relies on
        return TOO_OLD
    return None


def _child_env() -> dict[str, str]:
    env = dict(os.environ)
    # JARVIS's own keys (.env) aren't Claude Code's business: it signs in the
    # way it does in a terminal. (An ANTHROPIC_API_KEY would bill the API.)
    try:
        from dotenv import dotenv_values
        for key in dotenv_values(self_edit.ROOT / ".env"):
            env.pop(key, None)
    except Exception:  # noqa: BLE001 — no .env, or python-dotenv missing
        pass
    # Started from inside a Claude Code session (while developing JARVIS):
    # run as a fresh session, not as that session's child.
    if "CLAUDECODE" in env:
        for key in list(env):
            if key in ("CLAUDECODE", "CLAUDE_PID") or key.startswith(("CLAUDE_CODE_", "CLAUDE_AGENT_SDK")):
                del env[key]
    return env


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class _BasicLimits(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class _ExtendedLimits(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", _BasicLimits), ("IoInfo", _IoCounters),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateJobObjectW.restype = wintypes.HANDLE
    _k32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    _k32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    _k32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    _k32.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    _k32.CloseHandle.argtypes = (wintypes.HANDLE,)


def _contain(proc: subprocess.Popen) -> int | None:
    """Put `proc` in a kill-on-close job object, so Claude Code and anything it
    starts die with JARVIS, and cancelling kills the whole tree."""
    if sys.platform != "win32":
        return None
    job = _k32.CreateJobObjectW(None, None)
    if not job:
        return None
    info = _ExtendedLimits()
    info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if (_k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))  # extended limits
            and _k32.AssignProcessToJobObject(job, int(proc._handle))):
        return job
    _k32.CloseHandle(job)
    return None


@dataclass
class _Job:
    request: str
    prompt: str
    session_id: str
    resume: bool
    started: float = field(default_factory=time.time)
    change_id: str | None = None
    activity: str = "reading my code"
    cancelled: bool = False
    timed_out: bool = False
    proc: subprocess.Popen | None = None
    job_handle: int | None = None
    thread: threading.Thread | None = None


def _kill(job: _Job) -> None:
    if job.job_handle:
        _k32.TerminateJobObject(job.job_handle, 1)
    proc = job.proc
    if proc is not None and proc.poll() is None:
        proc.kill()


def _explain_failure(text: str, code: int | None) -> str:
    text = (text or "").strip()
    if re.search(r"log ?in|logged in|authenticat|credential|api key|oauth", text, re.IGNORECASE):
        return ("Claude Code isn't signed in. Open a terminal, run claude, sign in, "
                "then ask me again.")
    if re.search(r"usage limit|rate limit|quota|overloaded", text, re.IGNORECASE):
        return f"Claude Code couldn't run: {_clip(_speakable(text), 160)}"
    return f"Claude Code stopped with an error: {_clip(_speakable(text), 160) or f'exit code {code}'}"


# -- text helpers -----------------------------------------------------------------------

def _clip(text: str, limit: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _speakable(text: str, limit: int = 400) -> str:
    """Claude Code's final message, made fit for text-to-speech."""
    text = re.sub(r"```.*?```", " ", text or "", flags=re.DOTALL)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", text, flags=re.MULTILINE)
    text = text.replace("*", "")                     # **bold**, *italics*
    text = re.sub(r"[_#>|]+", " ", text)             # WAKE_WORD, headings, quotes, tables
    text = re.sub(r"\s+([.,!?;:])", r"\1", " ".join(text.split()))
    if len(text) > limit:
        cut = max(text.rfind(". ", 0, limit), text.rfind("? ", 0, limit), text.rfind("! ", 0, limit))
        text = text[:cut + 1] if cut > 0 else text[:limit].rsplit(" ", 1)[0] + "…"
    return text


_SWAP = {"you're": "I'm", "you've": "I've", "you'll": "I'll", "you'd": "I'd", "yourself": "myself",
         "yours": "mine", "your": "my", "i'm": "you're", "i've": "you've", "i'll": "you'll", "i'd": "you'd",
         "myself": "yourself", "mine": "yours", "my": "your", "me": "you", "i": "you"}
# "you" starts a clause after these ("so you speak", "when you wake"), else it's an object ("tells you").
_SUBJECT_AFTER = {"that", "when", "whenever", "if", "so", "and", "or", "but", "where", "because", "until",
                  "while", "then", "as", "once", "before", "after", "unless", "though", "since"}


def _from_my_side(text: str) -> str:
    """The user's words as JARVIS says them back: "you wait for me" -> "I wait for you"."""
    def swap(m: re.Match) -> str:
        word = m.group(0).lower()
        if word == "you":
            before = text[:m.start()].rstrip()
            words = re.findall(r"[a-z']+", before.lower())
            starts_clause = not words or before[-1:] in ",.;:!?" or words[-1] in _SUBJECT_AFTER
            return "I" if starts_clause else "me"
        return _SWAP[word]
    return re.sub(r"\b(?:you're|you've|you'll|you'd|yourself|yours|your|you|i'm|i've|i'll|i'd|"
                  r"myself|mine|my|me|i)\b", swap, text, flags=re.IGNORECASE)


def _tail(output: str, limit: int = 3000) -> str:
    output = output.strip()
    return output if len(output) <= limit else "…" + output[-limit:]


def _spoken_files(rec: dict) -> str:
    names = [Path(p).name for p in rec.get("changed", {})]
    if not names:
        return "no files"
    if len(names) > 3:
        return f"{len(names)} files"
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _details(rec: dict) -> str:
    """The dashboard's text for a change: request, summary, files, diff."""
    files = "\n".join(f"  {p}  (+{a} -{r})" for p, (a, r) in rec.get("stats", {}).items())
    diff = self_edit.diff_text(rec["id"])
    if len(diff) > 30000:
        diff = diff[:30000] + "\n… (cut; the full diff is in jarvis_data/self_edit/" + rec["id"] + "/changes.diff)"
    parts = [f'You asked: "{rec["request"]}"', rec.get("summary", "").strip()]
    if files:
        parts.append("Files:\n" + files)
    if rec.get("state") in self_edit.APPLIED:
        parts.append('Say "undo that change" to put it back.')
    if rec.get("error"):
        parts.append("Problem:\n" + rec["error"])
    if diff:
        parts.append(diff)
    return "\n\n".join(p for p in parts if p)


_STATE_WORDS = {
    "working": "is still in progress.",
    "ready": "is ready but not loaded yet. Say restart yourself to load it.",
    "launched": "is loaded.",
    "loaded": "is loaded and running.",
    "undone": "was undone.",
    "rolled_back": "didn't work out, so I undid it.",
    "crashed": "made me crash on startup, so I undid it.",
    "no_changes": "didn't need any code changes.",
}


# -- the agent ---------------------------------------------------------------------------

class CodeAgent:
    """One code change at a time, on its own thread. Thread-safe public methods."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._job: _Job | None = None
        self._pending: dict | None = None  # a question JARVIS asked: kind, request, session, at
        self._listeners: list[Callable[[str, dict], None]] = []

    def add_listener(self, fn: Callable[[str, dict], None]) -> None:
        """fn(kind, payload), called on whatever thread the event happens on."""
        self._listeners.append(fn)

    def _emit(self, kind: str, **payload) -> None:
        for fn in list(self._listeners):
            try:
                fn(kind, payload)
            except Exception as exc:  # noqa: BLE001
                print(f"[Coder] listener error: {exc}")

    @property
    def running(self) -> bool:
        with self._lock:
            return self._job is not None

    @property
    def awaiting_answer(self) -> bool:
        """JARVIS asked something about a code change and wants the reply."""
        with self._lock:
            return self._pending is not None and time.time() - self._pending["at"] < PENDING_TTL_SEC

    def _set_pending(self, kind: str, request: str, session: str | None = None) -> None:
        with self._lock:
            self._pending = {"kind": kind, "request": request, "session": session, "at": time.time()}

    def _take_pending(self) -> dict | None:
        with self._lock:
            pending, self._pending = self._pending, None
        if pending is None or time.time() - pending["at"] >= PENDING_TTL_SEC:
            return None
        return pending

    # -- what the user says ------------------------------------------------------

    def handle(self, text: str) -> str | None:
        """The reply if `text` is about JARVIS's own code (a request, the answer
        to a question JARVIS asked about one, undo, restart, ...), else None."""
        pending = self._take_pending()
        if pending is not None:
            reply = self._answer(pending, text)
            if reply is not None:
                return reply
        for regex, action in ((_CANCEL_RE, self.cancel), (_STATUS_RE, self.status),
                              (_UNDO_RE, self.undo), (_RESTART_RE, self.restart),
                              (_SHOW_RE, self.show_changes)):
            if regex.match(text or ""):
                return action()
        task = match_request(text)
        if task is not None:
            return self.request(text, task)
        return None

    def _answer(self, pending: dict, text: str) -> str | None:
        kind = pending["kind"]
        yes = match_answer(text)
        if kind == "confirm":
            if yes is None:
                return None  # not an answer: handle it as something new
            return self._start(pending["request"]) if yes else "Okay, I'll leave my code alone."
        if kind == "restart":
            if yes is None:
                return None
            return self.restart() if yes else "Okay. Say restart yourself whenever you're ready."
        if _DROP_RE.match(text or "") or (kind == "task" and yes is False):
            return "Okay, I'll leave it."
        if kind == "task":  # "What should I change in my code?"
            task = match_request(text)
            return self.request(text, task or text, confirm=False)
        # kind == "question": Claude Code asked something; this is the answer.
        return self._start(pending["request"], prompt=f'{config.USER_NAME} answered: "{text}"',
                           session=pending["session"])

    def request(self, text: str, task: str | None = None, confirm: bool | None = None) -> str:
        """Ask to change the code as `text` says; `task` is the part that says
        what (empty: ask what). Confirms first unless told not to."""
        task = (text if task is None else task).strip()
        if not task:
            self._set_pending("task", text)
            return "What should I change in my code?"
        problem = self._cannot_start()
        if problem:
            return problem
        if config.CODER_CONFIRM if confirm is None else confirm:
            self._set_pending("confirm", text)
            what = _from_my_side(_clip(task, 160)).rstrip(".?!")
            return f"You want me to change my own code: {what}. Shall I go ahead?"
        return self._start(text)

    def _cannot_start(self) -> str | None:
        with self._lock:
            job = self._job
        if job is not None:
            return (f'I\'m still working on "{_clip(job.request, 80)}". Say cancel the code change '
                    "to stop it, or ask me again when I'm done.")
        return _claude_problem()

    def _start(self, request: str, prompt: str | None = None, session: str | None = None) -> str:
        problem = self._cannot_start()
        if problem:
            return problem
        session = session or self._follow_up_session()
        job = _Job(request=request, prompt=prompt or _first_prompt(request),
                   session_id=session or str(uuid.uuid4()), resume=session is not None)
        with self._lock:
            if self._job is not None:
                return "I'm already changing my code."
            self._job = job
        job.thread = threading.Thread(target=self._run, args=(job,), daemon=True, name="coder")
        job.thread.start()
        return "On it. I'll work on my code in the background and tell you when it's ready."

    @staticmethod
    def _follow_up_session() -> str | None:
        """Continue the last change's Claude Code session if it was recent and
        is still in place, so "make it a bit faster" knows what "it" is."""
        rec = self_edit.latest()
        if (rec is not None and rec.get("session_id") and rec["state"] in self_edit.APPLIED + ("no_changes",)
                and time.time() - (rec.get("finished") or 0) < FOLLOW_UP_SEC):
            return rec["session_id"]
        return None

    def cancel(self) -> str:
        with self._lock:
            job = self._job
        if job is None:
            return "I'm not changing my code right now."
        job.cancelled = True
        _kill(job)
        if job.thread is not None:
            job.thread.join(timeout=20)  # it rolls back on its way out
            if job.thread.is_alive():
                return "Stopping. I'll put my code back as soon as the current step ends."
        return "Stopped. My code is back the way it was."

    def status(self) -> str:
        with self._lock:
            job = self._job
        if job is not None:
            minutes = int(time.time() - job.started) // 60
            so_far = "under a minute" if minutes < 1 else f"{minutes} minute{'s' if minutes != 1 else ''}"
            return f"Still working on it: {job.activity}. {so_far} so far."
        rec = self_edit.latest()
        if rec is None:
            return "I haven't changed my code yet."
        return f'My last code change, "{_clip(rec["request"], 80)}", {_STATE_WORDS.get(rec["state"], rec["state"])}'

    def undo(self) -> str:
        if self.running:
            return "I'm in the middle of a change. Say cancel the code change to stop it."
        ok, message, rec = self_edit.undo_latest()
        if not ok or rec is None:
            return message
        what = " ".join(filter(None, (f'I undid my change "{_clip(rec["request"], 80)}".', message)))
        if rec.get("state_before_undo") == "ready":
            return what + " It was never loaded, so there's nothing else to do."
        self._set_pending("restart", rec["request"])
        return what + " Shall I restart to load my old code?"

    def restart(self) -> str:
        if self.running:
            return "I'm in the middle of changing my code. Let me finish, or say cancel the code change."
        self._emit("restart")
        return "Restarting now. I'll be back in a few seconds."

    def show_changes(self) -> str:
        rec = self_edit.latest(self_edit.APPLIED + ("undone",))
        if rec is None:
            return "I haven't changed my code recently."
        self._emit("show", title=f"Code change: {_clip(rec['request'], 60)}", details=_details(rec))
        return (f'For "{_clip(rec["request"], 80)}" I edited {_spoken_files(rec)}. '
                "The full changes are on the dashboard.")

    def shutdown(self) -> None:
        """JARVIS is closing: stop a change in progress (it rolls back)."""
        with self._lock:
            job = self._job
        if job is not None:
            job.cancelled = True
            _kill(job)
            if job.thread is not None:
                job.thread.join(timeout=10)

    # -- the work ------------------------------------------------------------------

    def _activity(self, job: _Job, text: str) -> None:
        if job.cancelled:
            raise _Cancelled()
        if text != job.activity:
            job.activity = text
            self._emit("activity", text=text)

    @staticmethod
    def _roll_back(job: _Job, error: str) -> str:
        """Undo whatever this job changed; returns the dashboard details."""
        if not job.change_id:
            return ""
        try:
            return _details(self_edit.rollback(job.change_id, error=error))
        except Exception as exc:  # noqa: BLE001
            print(f"[Coder] rollback failed: {exc!r}")
            return f"Putting the code back failed too ({exc}). Run .\\run -Undo to retry."

    def _run(self, job: _Job) -> None:
        kind, text, extra = "failed", "", {}
        try:
            job.change_id = self_edit.begin(job.request, job.session_id)
            self._emit("started", request=job.request)
            print(f"[Coder] {job.request!r} (session {job.session_id}, change {job.change_id})")
            try:
                result = self._claude(job, job.prompt)
            except _SessionGone:  # the session to continue was deleted: start a new one
                job.session_id, job.resume = str(uuid.uuid4()), False
                first = _first_prompt(job.request)
                result = self._claude(job, first if job.prompt == first else f"{first}\n\n{job.prompt}")
            changed = self_edit.changed_files(job.change_id)
            report, warning = self._verify(job, changed) if changed else (None, "")
            for _ in range(max(0, config.CODER_FIX_ATTEMPTS)):
                if report is None:
                    break
                self._activity(job, "fixing a problem the checks found")
                result = self._claude(job, FIX_PROMPT.format(report=report))
                changed = self_edit.changed_files(job.change_id)
                report, warning = self._verify(job, changed) if changed else (None, "")
            summary = str(result.get("result") or "").strip()
            if report is not None:
                rec = self_edit.rollback(job.change_id, error=report)
                kind, text = "failed", ("My change didn't pass the checks, so I undid it. "
                                        "The details are on the dashboard.")
                extra = {"title": f"Code change failed: {_clip(job.request, 60)}", "details": _details(rec)}
            elif not changed:
                rec = self_edit.finish(job.change_id, "no_changes", summary, job.session_id)
                said = _speakable(summary) or "I looked, but didn't need to change anything."
                if said.endswith("?"):
                    self._set_pending("question", job.request, session=job.session_id)
                    kind, text, extra = "ask", said, {"listen": True}
                else:
                    kind, text = "done", f"I didn't change any code. {said}"
                    extra = {"title": f"No code changed: {_clip(job.request, 60)}", "details": _details(rec)}
            else:
                rec = self_edit.finish(job.change_id, "ready", summary, job.session_id)
                self._set_pending("restart", job.request)
                said = _speakable(summary) or f"Done. I edited {_spoken_files(rec)}."
                kind = "done"
                text = " ".join(filter(None, (said, warning, "Shall I restart now to load it?")))
                extra = {"listen": True, "title": f"Code change ready: {_clip(job.request, 60)}",
                         "details": _details(rec)}
        except _Cancelled:
            details = self._roll_back(job, "Cancelled.")
            kind, text = "stopped", "Code change cancelled; my code is back the way it was."
            extra = {"quiet": True, "title": f"Code change cancelled: {_clip(job.request, 60)}", "details": details}
        except Exception as exc:  # noqa: BLE001
            print(f"[Coder] error: {exc!r}")
            details = self._roll_back(job, str(exc))
            kind = "failed"
            text = str(exc) if isinstance(exc, CoderError) else f"I hit a problem changing my code: {_clip(str(exc), 160)}"
            extra = {"title": f"Code change failed: {_clip(job.request, 60)}", "details": details or text}
        finally:
            with self._lock:
                self._job = None
            print(f"[Coder] {kind}: {text}")
            self._emit(kind, text=text, request=job.request, **extra)

    def _claude(self, job: _Job, prompt: str) -> dict:
        """Run one Claude Code turn in this job's session; returns its result event."""
        if job.cancelled:
            raise _Cancelled()
        problem = _claude_problem()
        if problem:
            raise CoderError(problem)
        args = [find_claude(), "-p", "--output-format", "stream-json", "--verbose",
                "--restricted", "--strict-mcp-config", "--permission-mode", "dontAsk",
                "--tools", ",".join(FILE_TOOLS), "--allowedTools", *FILE_TOOLS,
                "--disallowedTools", *DENY_RULES, "--append-system-prompt", _instructions()]
        if config.CODER_MODEL:
            args += ["--model", config.CODER_MODEL]
        if job.resume:
            args += ["--resume", job.session_id]
        else:
            args += ["--session-id", job.session_id, "--name", f"JARVIS: {_clip(job.request, 50)}"]
        job.resume = True  # fix-up rounds continue the same session
        proc = subprocess.Popen(args, cwd=self_edit.ROOT, env=_child_env(), stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
        job.proc, job.job_handle = proc, _contain(proc)
        if job.cancelled:  # cancelled while it was starting
            _kill(job)
        errors: list[bytes] = []
        drain = threading.Thread(target=lambda: errors.append(proc.stderr.read()), daemon=True)
        drain.start()
        timer = threading.Timer(config.CODER_TIMEOUT_MIN * 60, self._time_out, args=(job,))
        timer.daemon = True
        timer.start()
        result = None
        try:
            try:
                proc.stdin.write(prompt.encode("utf-8"))
                proc.stdin.close()
            except OSError:
                pass  # it exited already; stderr says why
            for raw in proc.stdout:
                try:
                    event = json.loads(raw)
                except ValueError:
                    continue
                if event.get("type") == "assistant":
                    self._on_message(job, event)
                elif event.get("type") == "result":
                    result = event
            proc.wait()
            drain.join(timeout=5)
        finally:
            timer.cancel()
            if job.job_handle:
                _k32.CloseHandle(job.job_handle)  # kills anything it left running
            job.proc, job.job_handle = None, None
        if job.cancelled:
            raise _Cancelled()
        if job.timed_out:
            raise CoderError(f"Claude Code was still going after {config.CODER_TIMEOUT_MIN:g} minutes, "
                             "so I stopped it and undid its changes.")
        if result is not None and not result.get("is_error"):
            return result
        stderr = b"".join(errors).decode("utf-8", "replace")
        if "No conversation found" in stderr:
            raise _SessionGone()
        detail = (result or {}).get("result") or stderr or (result or {}).get("subtype", "")
        raise CoderError(_explain_failure(str(detail), proc.returncode))

    @staticmethod
    def _time_out(job: _Job) -> None:
        job.timed_out = True
        _kill(job)

    def _on_message(self, job: _Job, event: dict) -> None:
        for block in event.get("message", {}).get("content", []):
            if block.get("type") != "tool_use":
                continue
            name, args = block.get("name", ""), block.get("input") or {}
            path = Path(str(args.get("file_path") or args.get("path") or "")).name
            if name == "Read" and path:
                self._activity(job, f"reading {path}")
            elif name in ("Edit", "Write") and path:
                self._activity(job, f"editing {path}")
            elif name in ("Grep", "Glob"):
                self._activity(job, "searching my code")

    # -- checks ----------------------------------------------------------------------

    def _python(self, job: _Job, args: list[str], cwd: Path, timeout: float) -> tuple[bool, str]:
        """Run the venv's Python; (succeeded, output). Cancelling kills it."""
        if job.cancelled:
            raise _Cancelled()
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
        proc = subprocess.Popen([sys.executable, *args], cwd=cwd, env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
        job.proc = proc
        try:
            out, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            out = proc.communicate()[0] + f"\n(timed out after {timeout:g} s)".encode()
        finally:
            job.proc = None
        if job.cancelled:
            raise _Cancelled()
        return proc.returncode == 0, out.decode("utf-8", "replace")

    def _app_checks(self, job: _Job, tree: Path) -> tuple[str, str] | None:
        """(step, report) if the app in `tree` doesn't import or its tests fail."""
        self._activity(job, "checking that I still start")
        ok, out = self._python(job, ["-c", "import jarvis.main"], tree, CHECK_TIMEOUT_SEC)
        if not ok:
            return "import", 'python -c "import jarvis.main" failed:\n' + _tail(out)
        tests = sorted((tree / "tests").glob("test_*.py"))
        if not tests:
            return None
        self._activity(job, "running the tests")
        if importlib.util.find_spec("pytest") is not None:
            ok, out = self._python(job, ["-m", "pytest", "-q", "-x", "tests"], tree, CHECK_TIMEOUT_SEC)
            return None if ok else ("tests", "python -m pytest -q -x tests failed:\n" + _tail(out))
        for test in tests:
            rel = test.relative_to(tree).as_posix()
            ok, out = self._python(job, [rel], tree, CHECK_TIMEOUT_SEC)
            if not ok:
                return "tests", f"python {rel} failed:\n" + _tail(out)
        return None

    def _checks(self, job: _Job, changed: list[str]) -> tuple[str, str] | None:
        """(step, report) for the first check the changed project fails, else None."""
        root = self_edit.ROOT
        python_files = [p for p in changed if p.endswith(".py") and (root / p).is_file()]
        for rel in python_files:
            try:
                compile((root / rel).read_bytes(), rel, "exec", dont_inherit=True)
            except (SyntaxError, ValueError) as exc:
                return "syntax", "".join(traceback.format_exception_only(exc)).strip()
        if "requirements.txt" in changed:
            self._activity(job, "installing new packages")
            ok, out = self._python(job, ["-m", "pip", "install", "-r", "requirements.txt"], root, PIP_TIMEOUT_SEC)
            if not ok:
                return "requirements", "pip install -r requirements.txt failed:\n" + _tail(out)
        if not any(p.endswith(".py") for p in changed) and "requirements.txt" not in changed:
            return None  # docs, settings examples, the dashboard page...
        return self._app_checks(job, root)

    def _verify(self, job: _Job, changed: list[str]) -> tuple[str | None, str]:
        """(failure report or None, warning to mention)."""
        failure = self._checks(job, changed)
        if failure is None:
            return None, ""
        step, report = failure
        if step in ("import", "tests"):
            # Was it already failing before? Then it isn't this change's fault.
            before = self._app_checks(job, self_edit.snapshot_dir(job.change_id))
            if before is not None and before[0] == step:
                return None, f"The {step} check was already failing before my change, so I couldn't fully test it."
        return report, ""


# -- recognising requests ---------------------------------------------------------------

_LEAD = (r"^\s*(?:(?:hey\s+)?jarvis[,.!]?\s+)?(?:(?:please|can\s+you|could\s+you|would\s+you|will\s+you|"
         r"i\s+want\s+you\s+to|i'?d\s+like\s+you\s+to|i\s+need\s+you\s+to|go\s+ahead\s+and)[,\s]+)*")
_SELF = (r"(?:your(?:\s+own)?\s+(?:code(?:\s*base)?|source(?:\s+code)?|program(?:ming)?|software|scripts?)"
         r"|jarvis'?s?(?:\s+own)?\s+(?:code(?:\s*base)?|source(?:\s+code)?)|yourself)")
_EDIT = (r"(?:change|update|modify|edit|rewrite|re-?write|refactor|fix|improve|tweak|adjust|patch|"
         r"upgrade|reprogram|re-?program|extend|alter)")
_FLAGS = re.IGNORECASE | re.DOTALL
_REQUEST_RES = (
    # "change your code so that ...", "upgrade yourself to ...", "fix your code: ..."
    re.compile(_LEAD + _EDIT + r"\s+" + _SELF + r"\b[\s,:;.!-]*(?:so\s+(?:that\s+)?|such\s+that\s+|"
               r"in\s+order\s+to\s+|to\s+|and\s+|by\s+|with\s+)?(?P<task>.*)$", _FLAGS),
    # "in your code, make the wake word friday"
    re.compile(_LEAD + r"(?:in|inside|within)\s+" + _SELF + r"[\s,:;.-]+(?P<task>.+)$", _FLAGS),
    # "make the wake word friday in your code" (an instruction, not "how many files are in your code")
    re.compile(_LEAD + r"(?P<task>(?:make|set|change|add|remove|delete|rename|replace|use|turn|switch|move|"
               r"increase|decrease|raise|lower|disable|enable|fix|put)\s+.+?)\s+in\s+your(?:\s+own)?\s+"
               r"(?:code(?:\s*base)?|source(?:\s+code)?)[\s.!]*$", _FLAGS),
    # "give yourself the ability to ...", "teach yourself to ...", "program yourself to ..."
    re.compile(_LEAD + r"(?P<task>(?:give\s+yourself\s+(?:the\s+|a\s+|an\s+)?(?:new\s+)?(?:ability|abilities|power|"
               r"option|feature|capability|command|skill|setting|mode)|(?:teach|program)\s+yourself\s+to)\b.+)$", _FLAGS),
    # "add a feature to your code that ...", "add a voice command to yourself for ..."
    re.compile(_LEAD + r"(?P<task>(?:add|build|implement|create|write|make)\s+(?:(?:a|an|the|some|another)\s+)?"
               r"(?:new\s+)?(?:feature|command|voice\s+command|ability|function|capability|option|setting|"
               r"tool|skill|mode|shortcut)s?\b.*?\b(?:to|in|into|for|on)\s+" + _SELF + r"\b.*)$", _FLAGS),
    # "there's a bug in your code where ..."
    re.compile(_LEAD + r"(?P<task>there(?:'s|\s+is)\s+an?\s+(?:bug|problem|mistake|typo|issue|error)\s+in\s+"
               + _SELF + r"\b.*)$", _FLAGS),
    # explicit: "code change: ...", "self edit: ...", "developer mode, ..."
    re.compile(_LEAD + r"(?:code\s+change|self[\s-]?edit|dev(?:eloper)?\s+mode|code\s+mode)[\s,:;.-]+(?P<task>.+)$", _FLAGS),
)
_CHANGE = r"(?:code\s+)?(?:change|changes|edit|edits|update|upgrade)"
_CANCEL_RE = re.compile(
    _LEAD + r"(?:stop|cancel|abort|halt|kill)\s+(?:(?:the|your|that|this)\s+)?(?:code\s+(?:change|edit|update)s?"
    r"|coding|self[\s-]?edit(?:ing)?|(?:changing|editing|updating|rewriting)\s+(?:your|the)\s+(?:own\s+)?code)\b",
    re.IGNORECASE)
_STATUS_RE = re.compile(
    _LEAD + r"(?:how(?:'s|\s+is)\s+(?:(?:the|that|your|my)\s+" + _CHANGE + r"|(?:the\s+)?coding)\s+(?:going|coming)"
    r"|are\s+you\s+(?:done|finished|still)\s+(?:with\s+)?(?:coding|(?:the|that|your)\s+" + _CHANGE
    + r"|changing\s+your\s+code)|(?:what(?:'s|\s+is)\s+the\s+)?status\s+of\s+(?:the|that|your)\s+" + _CHANGE
    + r"|code\s+(?:change\s+)?status)\b", re.IGNORECASE)
_UNDO_RE = re.compile(
    _LEAD + r"(?:undo|revert|roll\s*back|reverse|take\s+back)\s+(?:(?:that|the|your|this|my)\s+)?"
    r"(?:(?:last|latest|previous|recent)\s+)?(?:" + _CHANGE + r"|(?:changes?\s+to\s+)?" + _SELF + r")\b",
    re.IGNORECASE)
_RESTART_RE = re.compile(
    _LEAD + r"(?:(?:restart|reboot|relaunch|re-launch|reload)\s+(?:yourself|jarvis|your\s+(?:code|program|app))"
    r"|(?:apply|load)\s+(?:the|that|your|my)\s+(?:new\s+)?(?:" + _CHANGE + r"|code))\b[\w\s,.!']*$",
    re.IGNORECASE)
_SHOW_RE = re.compile(
    _LEAD + r"(?:show\s+me\s+(?:the\s+|your\s+)?(?:last\s+)?(?:code\s+changes?|changes?\s+to\s+your\s+code|diff)"
    r"|show\s+me\s+(?:the|your)\s+(?:last\s+)?changes?"
    r"|show\s+me\s+what\s+you\s+changed|what\s+(?:did|have)\s+you\s+changed?\s+in\s+your\s+code)\b",
    re.IGNORECASE)
_DROP_RE = re.compile(r"^\s*(?:never\s*mind|forget\s+(?:about\s+)?it|cancel(?:\s+that)?|skip\s+it|leave\s+it|"
                      r"don'?t\s+bother)\b", re.IGNORECASE)


def match_request(text: str) -> str | None:
    """What to change if `text` asks JARVIS to change its own code ("" if it
    doesn't say what), else None."""
    for regex in _REQUEST_RES:
        m = regex.match(text or "")
        if m:
            return m.group("task").strip(" \t\n,.;:!-")
    return None


agent = CodeAgent()
