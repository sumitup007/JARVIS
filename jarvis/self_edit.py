"""Snapshots, undo and crash recovery for JARVIS's changes to its own code.

coder.py has Claude Code edit JARVIS's source when you ask by voice. Before
each change this module copies every project file git would see (tracked,
plus untracked files that aren't ignored) into jarvis_data/self_edit/<id>/,
so the change can be undone exactly, byte for byte.

A change goes through these states:
  working      Claude Code is editing; the snapshot exists
  ready        edited and checked; on disk, not loaded yet
  launched     a new JARVIS process started with it, not yet known to be healthy
  loaded       JARVIS ran with it for a while without crashing
  no_changes   Claude Code didn't change anything
  rolled_back  reverted automatically (checks failed, cancelled, interrupted)
  crashed      reverted by the launcher: JARVIS crashed on startup with it
  undone       reverted because you asked

Standard library only, and runnable as a script, so the launcher
(scripts/launch.ps1) can still undo a change that broke the rest of JARVIS:
  python -I jarvis/self_edit.py launching  before every start: ready -> launched
  python -I jarvis/self_edit.py recover    after a crash: undo changes that never
                                           booted; exit code 0 if it undid any
  python -I jarvis/self_edit.py undo       undo the latest change
  python -I jarvis/self_edit.py status     list recent changes
This file, scripts/launch.ps1 and run.cmd are that recovery path, so coder.py
never lets Claude Code edit them.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STORE = ROOT / "jarvis_data" / "self_edit"
RESTART_FLAG = STORE / "restart.flag"  # "restart me" for the launcher, written just before exiting
NOTICES_FILE = STORE / "notices.json"  # things to tell the user at the next start
LOCKED = ("jarvis/self_edit.py", "scripts/launch.ps1", "run.cmd")
APPLIED = ("ready", "launched", "loaded")  # states whose edits are on disk
MAX_FILE_BYTES = 5 * 1024 * 1024  # bigger files are hashed, not copied
KEEP_CHANGES = 20
_WALK_SKIP = {".git", ".venv", "venv", "__pycache__", "node_modules", "jarvis_data", "models"}
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# -- files ------------------------------------------------------------------------------

def project_files() -> list[str]:
    """Paths (relative, with /) of the files git would see: tracked, plus
    untracked ones that aren't ignored. Walks the folder if git isn't there."""
    paths: set[str] = set()
    try:
        out = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                             cwd=ROOT, capture_output=True, timeout=30, check=True,
                             creationflags=_NO_WINDOW).stdout
        paths = {p for p in out.decode("utf-8", "replace").split("\0") if p}
    except (OSError, subprocess.SubprocessError):
        for dirpath, dirnames, filenames in os.walk(ROOT):
            dirnames[:] = [d for d in dirnames if d not in _WALK_SKIP]
            for name in filenames:
                if name != ".env":  # secrets: never copied, and Claude Code can't touch it
                    paths.add(Path(dirpath, name).relative_to(ROOT).as_posix())
    return sorted(p for p in paths if not p.startswith("jarvis_data/") and (ROOT / p).is_file())


def _sha(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _text(path: Path) -> str | None:
    """A file's text for a diff: "" if it doesn't exist, None if it's binary."""
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return ""
    except OSError:
        return None
    if b"\0" in data[:8192]:
        return None
    return data.decode("utf-8", "replace").replace("\r\n", "\n")


# -- change records ---------------------------------------------------------------------

def _dir(change_id: str) -> Path:
    return STORE / change_id


def load(change_id: str) -> dict:
    return json.loads((_dir(change_id) / "change.json").read_text(encoding="utf-8"))


def _save(rec: dict) -> None:
    path = _dir(rec["id"]) / "change.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(rec, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def changes() -> list[dict]:
    """All change records, newest first."""
    if not STORE.is_dir():
        return []
    records = []
    for d in sorted(STORE.iterdir(), reverse=True):
        try:
            records.append(load(d.name))
        except (OSError, ValueError):
            continue
    return records


def latest(states: tuple[str, ...] | None = None) -> dict | None:
    for rec in changes():
        if states is None or rec["state"] in states:
            return rec
    return None


def _prune() -> None:
    dirs = sorted((d for d in STORE.iterdir() if (d / "change.json").is_file()), reverse=True)
    for d in dirs[KEEP_CHANGES:]:
        try:
            if load(d.name)["state"] != "working":
                shutil.rmtree(d, ignore_errors=True)
        except (OSError, ValueError):
            continue


def begin(request: str, session_id: str | None = None) -> str:
    """Snapshot the project before a change; returns the new change's id."""
    STORE.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    change_id, n = stamp, 1
    while _dir(change_id).exists():
        n += 1
        change_id = f"{stamp}-{n}"
    before = _dir(change_id) / "before"
    before.mkdir(parents=True)
    snapshot = {}
    for rel in project_files():
        src = ROOT / rel
        try:
            if src.stat().st_size > MAX_FILE_BYTES:
                snapshot[rel] = {"sha": _sha(src), "saved": False}
                continue
            data = src.read_bytes()
        except OSError:
            continue
        dst = before / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(data)
        snapshot[rel] = {"sha": hashlib.sha256(data).hexdigest(), "saved": True}
    _save({"id": change_id, "request": request, "state": "working", "pid": os.getpid(),
           "session_id": session_id, "created": time.time(), "finished": None,
           "summary": "", "error": "", "snapshot": snapshot, "changed": {}, "stats": {}})
    _prune()
    return change_id


def snapshot_dir(change_id: str) -> Path:
    """The full copy of the project taken by begin() (until finish() trims it)."""
    return _dir(change_id) / "before"


def changed_files(change_id: str) -> list[str]:
    """Files added, modified or deleted since the snapshot."""
    snap = load(change_id)["snapshot"]
    now = set(project_files())
    added = now - snap.keys()
    deleted = {p for p in snap if p not in now}
    modified = {p for p in snap.keys() & now if _sha(ROOT / p) != snap[p]["sha"]}
    return sorted(added | deleted | modified)


def _write_diff(rec: dict, paths: list[str]) -> None:
    lines: list[str] = []
    stats = {}
    for rel in paths:
        old = _text(_dir(rec["id"]) / "before" / rel) if rel in rec["snapshot"] else ""
        new = _text(ROOT / rel)
        if old is None or new is None:
            lines.append(f"Binary file changed: {rel}\n")
            stats[rel] = [0, 0]
            continue
        diff = list(difflib.unified_diff(old.splitlines(True), new.splitlines(True),
                                         f"a/{rel}", f"b/{rel}"))
        lines.extend(line if line.endswith("\n") else line + "\n" for line in diff)
        body = diff[2:]
        stats[rel] = [sum(1 for d in body if d.startswith("+")), sum(1 for d in body if d.startswith("-"))]
    (_dir(rec["id"]) / "changes.diff").write_text("".join(lines), encoding="utf-8")
    rec["stats"] = stats


def _trim_snapshot(rec: dict, keep: set[str]) -> None:
    """Drop the snapshot copies an undo won't need."""
    before = _dir(rec["id"]) / "before"
    for dirpath, _dirs, filenames in os.walk(before, topdown=False):
        for name in filenames:
            path = Path(dirpath, name)
            if path.relative_to(before).as_posix() not in keep:
                path.unlink(missing_ok=True)
        if Path(dirpath) != before and not any(Path(dirpath).iterdir()):
            Path(dirpath).rmdir()


def finish(change_id: str, state: str, summary: str = "", session_id: str | None = None) -> dict:
    """Record a change that stays on disk ("ready") or that changed nothing."""
    rec = load(change_id)
    paths = changed_files(change_id)
    _write_diff(rec, paths)
    rec["changed"] = {p: {"before": rec["snapshot"].get(p, {}).get("sha"), "after": _sha(ROOT / p)}
                      for p in paths}
    rec.update(state=state, summary=summary, finished=time.time(),
               session_id=session_id or rec.get("session_id"))
    _trim_snapshot(rec, set(paths))
    _save(rec)
    return rec


def _restore(rec: dict, paths: list[str]) -> list[str]:
    """Put `paths` back as they were in the snapshot; returns those it couldn't."""
    failed = []
    for rel in paths:
        target = ROOT / rel
        try:
            if rel not in rec["snapshot"]:  # the change created it
                target.unlink(missing_ok=True)
                parent = target.parent
                while parent != ROOT and parent.is_dir() and not any(parent.iterdir()):
                    parent.rmdir()
                    parent = parent.parent
                continue
            src = _dir(rec["id"]) / "before" / rel
            if not src.is_file():  # too big to have been copied
                failed.append(rel)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, target)
        except OSError:
            failed.append(rel)
    return failed


def rollback(change_id: str, error: str = "", state: str = "rolled_back") -> dict:
    """Revert everything changed since the snapshot (keeps the diff of what was tried)."""
    rec = load(change_id)
    paths = changed_files(change_id)
    _write_diff(rec, paths)
    failed = _restore(rec, paths)
    rec.update(state=state, error=error, finished=time.time(), restore_failed=failed,
               changed={p: {"before": rec["snapshot"].get(p, {}).get("sha"), "after": None}
                        for p in paths})
    _trim_snapshot(rec, set())
    _save(rec)
    return rec


def diff_text(change_id: str) -> str:
    try:
        return (_dir(change_id) / "changes.diff").read_text(encoding="utf-8")
    except OSError:
        return ""


def undo_latest() -> tuple[bool, str, dict | None]:
    """Undo the newest change still on disk: (ok, message, record). The
    message says why not, or (when ok) is empty unless a file couldn't be
    put back."""
    rec = latest(APPLIED + ("working",))
    if rec is None:
        return False, "There's no change of mine to undo.", None
    if rec["state"] == "working":
        return False, "I'm in the middle of a change. Cancel it first.", rec
    edited = [p for p, c in rec["changed"].items() if _sha(ROOT / p) != c["after"]]
    if edited:
        names = ", ".join(Path(p).name for p in edited[:3])
        return False, (f"{names} changed again after my edit, so undoing would throw that work "
                       "away. Use git to put it back instead."), rec
    failed = _restore(rec, list(rec["changed"]))
    rec["state_before_undo"] = rec["state"]
    rec.update(state="undone", undone=time.time())
    _save(rec)
    if failed:
        return True, f"I couldn't put back {', '.join(Path(p).name for p in failed)}.", rec
    return True, "", rec


# -- restarts and crash recovery ---------------------------------------------------------

def mark_launching() -> None:
    """The launcher is about to start JARVIS: ready changes are now being loaded."""
    for rec in changes():
        if rec["state"] == "ready":
            rec.update(state="launched", launched=time.time())
            _save(rec)


def confirm_boot() -> None:
    """JARVIS has been up for a while: the changes it loaded didn't crash it."""
    for rec in changes():
        if rec["state"] == "launched":
            rec["state"] = "loaded"
            _save(rec)


def recover() -> list[dict]:
    """After JARVIS crashed: undo every change it was started with but never
    confirmed healthy, newest first. Returns the undone records."""
    undone = []
    for rec in changes():
        if rec["state"] != "launched":
            continue
        # Files edited again since (by hand) are left alone.
        paths = [p for p, c in rec["changed"].items() if _sha(ROOT / p) == c["after"]]
        rec["restore_failed"] = _restore(rec, paths)
        rec.update(state="crashed", finished=time.time())
        _save(rec)
        add_notice(f'My code change "{rec["request"][:100]}" made me crash on startup, '
                   "so I undid it.")
        undone.append(rec)
    return undone


def startup() -> list[str]:
    """Call once when JARVIS starts: puts back changes a previous run left
    half-done, and returns the notices to tell the user."""
    for rec in changes():
        if rec["state"] == "working" and not _pid_alive(rec.get("pid")):
            rollback(rec["id"], error="JARVIS stopped while the change was being made")
            add_notice(f'I was in the middle of changing my code ("{rec["request"][:100]}") '
                       "when I shut down, so I put it back the way it was.")
    return consume_notices()


def add_notice(text: str) -> None:
    notices = _read_notices() + [text]
    STORE.mkdir(parents=True, exist_ok=True)
    NOTICES_FILE.write_text(json.dumps(notices), encoding="utf-8")


def _read_notices() -> list[str]:
    try:
        return list(json.loads(NOTICES_FILE.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return []


def consume_notices() -> list[str]:
    notices = _read_notices()
    NOTICES_FILE.unlink(missing_ok=True)
    return notices


def request_restart() -> None:
    STORE.mkdir(parents=True, exist_ok=True)
    RESTART_FLAG.write_text(str(os.getpid()), encoding="ascii")


def _pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True
    import ctypes  # os.kill(pid, 0) would terminate the process on Windows
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = ctypes.c_void_p
    handle = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        ok = k32.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code))
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    finally:
        k32.CloseHandle(ctypes.c_void_p(handle))


def wait_for_exit(pid: int, timeout: float = 20.0) -> None:
    """Block until process `pid` has exited (or `timeout` passes)."""
    deadline = time.time() + timeout
    while time.time() < deadline and _pid_alive(pid):
        time.sleep(0.2)


# -- command line (used by scripts/launch.ps1) --------------------------------------------

def main(argv: list[str]) -> int:
    command = argv[1] if len(argv) > 1 else "status"
    if command == "launching":
        mark_launching()
        return 0
    if command == "recover":
        undone = recover()
        for rec in undone:
            print(f'[jarvis] Undid the code change "{rec["request"][:80]}": JARVIS crashed on startup with it.')
        return 0 if undone else 1
    if command == "undo":
        ok, message, rec = undo_latest()
        if ok and rec is not None:
            message = f'Undid the code change "{rec["request"][:80]}". {message}'.strip()
        print(f"[jarvis] {message}")
        return 0 if ok else 1
    if command == "status":
        for rec in changes()[:10]:
            files = ", ".join(rec.get("changed", {})) or "-"
            print(f'{rec["id"]}  {rec["state"]:<11}  {rec["request"][:60]!r}  {files[:80]}')
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
