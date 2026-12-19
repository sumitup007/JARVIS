"""Checks for JARVIS changing its own code: snapshots, undo and crash recovery
(self_edit.py), and the coder's request matching and flow (coder.py) with a
fake Claude Code.

Nothing here runs Claude Code or touches the real project: every test works
on a throwaway project in a temp folder. Run with:
    python tests/test_self_edit.py      (pytest works too)
"""

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvis import coder, config, self_edit  # noqa: E402

FILES = {
    "jarvis/a.py": b"x = 1\r\n",          # CRLF must survive an undo byte for byte
    "README.md": b"hello\n",
    "old.txt": b"bye\n",
    "data.bin": b"\x00\x01\x02",
}


@contextmanager
def project(files=None):
    """A throwaway project folder for self_edit (and so coder) to work on."""
    tmp = Path(tempfile.mkdtemp(prefix="jarvis-self-edit-"))
    saved = (self_edit.ROOT, self_edit.STORE, self_edit.RESTART_FLAG, self_edit.NOTICES_FILE)
    try:
        for rel, data in (FILES if files is None else files).items():
            (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
            (tmp / rel).write_bytes(data)
        self_edit.ROOT = tmp
        self_edit.STORE = tmp / "jarvis_data" / "self_edit"
        self_edit.RESTART_FLAG = self_edit.STORE / "restart.flag"
        self_edit.NOTICES_FILE = self_edit.STORE / "notices.json"
        yield tmp
    finally:
        self_edit.ROOT, self_edit.STORE, self_edit.RESTART_FLAG, self_edit.NOTICES_FILE = saved
        shutil.rmtree(tmp, ignore_errors=True)


def edit(root, rel, data):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def dead_pid():
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


# -- self_edit ---------------------------------------------------------------------------

def test_undo_restores_exact_bytes():
    with project() as root:
        cid = self_edit.begin("make x 2")
        edit(root, "jarvis/a.py", b"x = 2\r\n")
        edit(root, "jarvis/new/b.py", b"y = 1\n")
        (root / "old.txt").unlink()
        edit(root, "data.bin", b"\x00\xff")
        assert self_edit.changed_files(cid) == ["data.bin", "jarvis/a.py", "jarvis/new/b.py", "old.txt"]
        rec = self_edit.finish(cid, "ready", "Set x to 2.")
        assert rec["stats"]["jarvis/a.py"] == [1, 1]
        diff = self_edit.diff_text(cid)
        assert "-x = 1" in diff and "+x = 2" in diff and "Binary file changed: data.bin" in diff
        # only the copies an undo needs are kept
        assert not (self_edit.snapshot_dir(cid) / "README.md").exists()
        ok, message, rec = self_edit.undo_latest()
        assert ok and message == "" and rec["state"] == "undone" and rec["state_before_undo"] == "ready"
        for rel, data in FILES.items():
            assert (root / rel).read_bytes() == data, rel
        assert not (root / "jarvis" / "new").exists()  # the folder it created goes too
        assert self_edit.undo_latest()[0] is False  # nothing left to undo


def test_undo_refuses_to_overwrite_later_edits():
    with project() as root:
        cid = self_edit.begin("make x 2")
        edit(root, "jarvis/a.py", b"x = 2\n")
        self_edit.finish(cid, "ready")
        edit(root, "jarvis/a.py", b"x = 3  # by hand\n")
        ok, message, _ = self_edit.undo_latest()
        assert not ok and "a.py" in message
        assert (root / "jarvis/a.py").read_bytes() == b"x = 3  # by hand\n"


def test_undo_steps_back_through_changes():
    with project() as root:
        first = self_edit.begin("x 2")
        edit(root, "jarvis/a.py", b"x = 2\n")
        self_edit.finish(first, "loaded")
        second = self_edit.begin("x 3")
        edit(root, "jarvis/a.py", b"x = 3\n")
        self_edit.finish(second, "ready")
        assert self_edit.undo_latest()[2]["id"] == second
        assert (root / "jarvis/a.py").read_bytes() == b"x = 2\n"
        assert self_edit.undo_latest()[2]["id"] == first
        assert (root / "jarvis/a.py").read_bytes() == b"x = 1\r\n"


def test_rollback_reverts_and_keeps_the_attempt():
    with project() as root:
        cid = self_edit.begin("break it")
        edit(root, "jarvis/a.py", b"x = (\n")
        edit(root, "extra.py", b"z = 1\n")
        rec = self_edit.rollback(cid, error="SyntaxError")
        assert rec["state"] == "rolled_back" and rec["error"] == "SyntaxError"
        assert (root / "jarvis/a.py").read_bytes() == b"x = 1\r\n" and not (root / "extra.py").exists()
        assert "+x = (" in self_edit.diff_text(cid)
        assert self_edit.undo_latest()[0] is False  # rolled-back changes aren't undoable


def test_crash_on_startup_undoes_the_new_change():
    with project() as root:
        cid = self_edit.begin("crashy")
        edit(root, "jarvis/a.py", b"x = 2\n")
        self_edit.finish(cid, "ready")
        self_edit.mark_launching()
        assert self_edit.load(cid)["state"] == "launched"
        undone = self_edit.recover()
        assert [r["id"] for r in undone] == [cid]
        assert self_edit.load(cid)["state"] == "crashed"
        assert (root / "jarvis/a.py").read_bytes() == b"x = 1\r\n"
        assert self_edit.recover() == []  # the launcher stops retrying
        notices = self_edit.startup()
        assert len(notices) == 1 and "crash" in notices[0]
        assert self_edit.startup() == []  # told once


def test_change_that_booted_fine_survives_a_later_crash():
    with project() as root:
        cid = self_edit.begin("fine")
        edit(root, "jarvis/a.py", b"x = 2\n")
        self_edit.finish(cid, "ready")
        self_edit.mark_launching()
        self_edit.confirm_boot()
        assert self_edit.load(cid)["state"] == "loaded"
        assert self_edit.recover() == []
        assert (root / "jarvis/a.py").read_bytes() == b"x = 2\n"


def test_startup_puts_back_an_interrupted_change():
    with project() as root:
        cid = self_edit.begin("interrupted")
        edit(root, "jarvis/a.py", b"half done\n")
        rec = self_edit.load(cid)
        rec["pid"] = dead_pid()
        self_edit._save(rec)
        alive = self_edit.begin("still running in this process")
        notices = self_edit.startup()
        assert len(notices) == 1 and "interrupted" in notices[0]
        assert self_edit.load(cid)["state"] == "rolled_back"
        assert self_edit.load(alive)["state"] == "working"  # its process is alive
        assert (root / "jarvis/a.py").read_bytes() == b"x = 1\r\n"


def test_command_line():
    with project() as root:
        assert self_edit.main(["self_edit.py", "undo"]) == 1
        cid = self_edit.begin("x 2")
        edit(root, "jarvis/a.py", b"x = 2\n")
        self_edit.finish(cid, "ready")
        assert self_edit.main(["self_edit.py", "status"]) == 0
        assert self_edit.main(["self_edit.py", "launching"]) == 0
        assert self_edit.main(["self_edit.py", "recover"]) == 0
        assert self_edit.main(["self_edit.py", "recover"]) == 1


# -- coder: recognising what was said ------------------------------------------------------

def test_request_matching():
    cases = {
        "change your code so that the wake word is hey friday": "the wake word is hey friday",
        "Jarvis, update yourself to speak faster": "speak faster",
        "please modify your own code to use sonnet": "use sonnet",
        "can you fix your code so the dashboard opens minimized": "the dashboard opens minimized",
        "update your code": "",
        "in your code, make the default volume 40": "make the default volume 40",
        "make the wake word friday in your code": "make the wake word friday",
        "code change: lower the clap threshold": "lower the clap threshold",
    }
    for text, task in cases.items():
        assert coder.match_request(text) == task, (text, coder.match_request(text))
    for text in ("add a new voice command to yourself that tells jokes",
                 "give yourself the ability to read my calendar",
                 "teach yourself to tell the time in Tokyo",
                 "there's a bug in your code where reminders repeat twice"):
        assert coder.match_request(text) == text, text
    for text in ("what's the weather", "open chrome", "take over and open notepad",
                 "how many files are in your code", "change the volume to 40", "fix my code",
                 "type change your code", "undo", "restart my computer", "give yourself a break",
                 "update my resume", "what can you do"):
        assert coder.match_request(text) is None, text


def test_command_matching():
    groups = {
        coder._CANCEL_RE: ("cancel the code change", "stop coding", "jarvis stop changing your code"),
        coder._STATUS_RE: ("how's the code change going", "are you done coding", "code status"),
        coder._UNDO_RE: ("undo that change", "revert your last code change", "roll back your code",
                         "undo the changes to your code"),
        coder._RESTART_RE: ("restart yourself", "jarvis, reload your code", "apply the update",
                            "restart yourself now please"),
        coder._SHOW_RE: ("show me the diff", "show me what you changed", "what did you change in your code",
                         "show me the changes"),
    }
    for regex, texts in groups.items():
        for text in texts:
            assert regex.match(text), text
    for text in ("undo", "restart", "stop", "restart spotify", "restart my computer", "cancel that",
                 "undo typing"):
        assert not any(regex.match(text) for regex in groups), text


def test_speakable():
    text = "I changed `WAKE_WORD` in **config.py**.\n\n- It loads on restart.\n```py\nx = 1\n```"
    assert coder._speakable(text) == "I changed WAKE WORD in config.py. It loads on restart."
    long = "One sentence here. " * 40
    assert len(coder._speakable(long)) <= 400 and coder._speakable(long).endswith(".")


def test_confirmation_speaks_from_jarvis_side():
    cases = {
        "you wait 10 seconds for me to start talking": "I wait 10 seconds for you to start talking",
        "you remind me to drink water when I wake up": "I remind you to drink water when you wake up",
        "there's a bug in your code where it tells you the time": "there's a bug in my code where it tells me the time",
        "the wake word is hey friday": "the wake word is hey friday",
    }
    for said, heard in cases.items():
        assert coder._from_my_side(said) == heard, (said, coder._from_my_side(said))


def test_child_env_hides_jarvis_keys_and_parent_session():
    with project({".env": b"GEMINI_API_KEY=abc\nJARVIS_FOO=1\n"}):
        saved = dict(os.environ)
        try:
            os.environ.update(GEMINI_API_KEY="abc", JARVIS_FOO="1", CLAUDECODE="1",
                              CLAUDE_CODE_SESSION_ID="parent", PATH_KEEP="yes")
            env = coder._child_env()
            assert "GEMINI_API_KEY" not in env and "JARVIS_FOO" not in env
            assert "CLAUDECODE" not in env and "CLAUDE_CODE_SESSION_ID" not in env
            assert env["PATH_KEEP"] == "yes"
        finally:
            os.environ.clear()
            os.environ.update(saved)


def test_sandbox_rules():
    assert "Read(./.env)" in coder.DENY_RULES and "Edit(./.env)" in coder.DENY_RULES
    assert "Read(./jarvis_data/**)" in coder.DENY_RULES
    for locked in ("jarvis/self_edit.py", "scripts/launch.ps1", "run.cmd"):
        assert f"Edit(./{locked})" in coder.DENY_RULES
    assert coder.FILE_TOOLS == ("Read", "Edit", "Write", "Glob", "Grep")  # no shell, no web


# -- coder: the flow, with a fake Claude Code ------------------------------------------------

class Harness:
    """A CodeAgent whose Claude Code turns and app checks are scripted."""

    def __init__(self, root, turns, app_check=None):
        self.root = root
        self.turns = list(turns)  # each: fn(job, prompt) -> result text
        self.prompts = []
        self.sessions = []
        self.events = []
        self.agent = coder.CodeAgent()
        self.agent.add_listener(lambda kind, payload: self.events.append((kind, payload)))
        self.agent._claude = self._claude
        self.agent._app_checks = app_check or (lambda job, tree: None)

    def _claude(self, job, prompt):
        self.prompts.append(prompt)
        self.sessions.append(job.session_id)
        text = self.turns.pop(0)(job, prompt)
        return {"type": "result", "result": text, "session_id": job.session_id}

    def wait(self, *kinds, timeout=10.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            for kind, payload in self.events:
                if kind in kinds:
                    self.events.remove((kind, payload))
                    return kind, payload
            time.sleep(0.02)
        raise AssertionError(f"no {kinds} event; got {self.events}")


@contextmanager
def coder_setup(confirm=True, fix_attempts=1):
    saved = (coder._claude_problem, config.CODER_CONFIRM, config.CODER_FIX_ATTEMPTS)
    coder._claude_problem = lambda: None
    config.CODER_CONFIRM, config.CODER_FIX_ATTEMPTS = confirm, fix_attempts
    try:
        yield
    finally:
        coder._claude_problem, config.CODER_CONFIRM, config.CODER_FIX_ATTEMPTS = saved


def writes(rel, data, reply):
    def turn(job, prompt):
        edit(self_edit.ROOT, rel, data)
        return reply
    return turn


def test_confirm_change_then_restart():
    with project() as root, coder_setup():
        h = Harness(root, [writes("jarvis/a.py", b"x = 2\n", "I set `x` to 2. It loads after a restart.")])
        reply = h.agent.handle("change your code so that x is 2")
        assert reply.endswith("Shall I go ahead?") and "x is 2" in reply and h.agent.awaiting_answer
        assert h.agent.handle("yes").startswith("On it")
        kind, payload = h.wait("done", "failed")
        assert kind == "done", payload
        assert payload["text"] == "I set x to 2. It loads after a restart. Shall I restart now to load it?"
        assert payload["listen"] and "+x = 2" in payload["details"]
        assert h.prompts == [f'{config.USER_NAME} said: "change your code so that x is 2"']
        assert self_edit.latest()["state"] == "ready"
        assert h.agent.handle("yes").startswith("Restarting now")
        h.wait("restart")


def test_saying_no_changes_nothing():
    with project() as root, coder_setup():
        h = Harness(root, [])
        h.agent.handle("update yourself to speak faster")
        assert h.agent.handle("no") == "Okay, I'll leave my code alone."
        assert self_edit.latest() is None and h.prompts == []


def test_failed_checks_get_a_fix_round_then_roll_back():
    with project() as root, coder_setup(confirm=False, fix_attempts=1):
        h = Harness(root, [writes("jarvis/a.py", b"x = (\n", "Done."),
                           writes("jarvis/a.py", b"x = ((\n", "Fixed.")])
        h.agent.handle("change your code so that x is broken")
        kind, payload = h.wait("done", "failed")
        assert kind == "failed" and "undid it" in payload["text"]
        assert len(h.prompts) == 2 and "SyntaxError" in h.prompts[1]
        assert h.sessions[0] == h.sessions[1]  # the fix continues the same session
        assert (root / "jarvis/a.py").read_bytes() == b"x = 1\r\n"
        assert self_edit.latest()["state"] == "rolled_back"


def test_fix_round_that_works():
    with project() as root, coder_setup(confirm=False, fix_attempts=1):
        h = Harness(root, [writes("jarvis/a.py", b"x = (\n", "Done."),
                           writes("jarvis/a.py", b"x = (2)\n", "x is now 2.")])
        h.agent.handle("change your code so that x is 2")
        kind, payload = h.wait("done", "failed")
        assert kind == "done" and payload["text"].startswith("x is now 2.")
        assert (root / "jarvis/a.py").read_bytes() == b"x = (2)\n"


def test_failure_that_was_already_there_is_only_a_warning():
    def app_check(job, tree):  # the tests fail before and after the change
        return ("tests", "test_thing failed")
    with project() as root, coder_setup(confirm=False):
        h = Harness(root, [writes("jarvis/a.py", b"x = 2\n", "Set x to 2.")], app_check)
        h.agent.handle("change your code so that x is 2")
        kind, payload = h.wait("done", "failed")
        assert kind == "done" and "already failing before my change" in payload["text"]
        assert len(h.prompts) == 1  # no fix round for someone else's failure


def test_claude_question_is_answered_in_the_same_session():
    with project() as root, coder_setup(confirm=False):
        h = Harness(root, [lambda job, prompt: "Which voice, Ava or Andrew?",
                           writes("jarvis/a.py", b"VOICE = 'ava'\n", "Your voice is now Ava.")])
        h.agent.handle("change your code to use a different voice")
        kind, payload = h.wait("ask", "done", "failed")
        assert kind == "ask" and payload["text"] == "Which voice, Ava or Andrew?" and payload["listen"]
        assert self_edit.latest()["state"] == "no_changes"
        assert h.agent.handle("Ava").startswith("On it")
        kind, payload = h.wait("done", "failed")
        assert kind == "done", payload
        assert h.prompts[1] == f'{config.USER_NAME} answered: "Ava"' and h.sessions[0] == h.sessions[1]


def test_follow_up_request_continues_the_session():
    with project() as root, coder_setup(confirm=False):
        h = Harness(root, [writes("jarvis/a.py", b"x = 2\n", "x is 2."),
                           writes("jarvis/a.py", b"x = 3\n", "x is 3.")])
        h.agent.handle("change your code so that x is 2")
        h.wait("done")
        h.agent.handle("change your code so that it's one higher")
        h.wait("done")
        assert h.sessions[0] == h.sessions[1]


def test_deleted_session_starts_a_fresh_one():
    def gone(job, prompt):
        raise coder._SessionGone()

    with project() as root, coder_setup(confirm=False):
        h = Harness(root, [writes("jarvis/a.py", b"x = 2\n", "x is 2."), gone,
                           writes("jarvis/a.py", b"x = 3\n", "x is 3.")])
        h.agent.handle("change your code so that x is 2")
        h.wait("done")
        h.agent.handle("change your code so that it's one higher")  # continues the session...
        kind, payload = h.wait("done", "failed")
        assert kind == "done", payload
        assert h.sessions[1] == h.sessions[0] and h.sessions[2] != h.sessions[0]  # ...which was gone
        assert h.prompts[2] == f'{config.USER_NAME} said: "change your code so that it\'s one higher"'
        assert self_edit.latest()["session_id"] == h.sessions[2]


def test_cancel_puts_the_code_back():
    started = threading.Event()

    def slow(job, prompt):
        edit(self_edit.ROOT, "jarvis/a.py", b"half done\n")
        started.set()
        while not job.cancelled:
            time.sleep(0.01)
        raise coder._Cancelled()

    with project() as root, coder_setup(confirm=False):
        h = Harness(root, [slow])
        h.agent.handle("change your code so that x is 2")
        assert started.wait(5)
        assert "still working" in h.agent.handle("change your code so that y is 3").lower()
        assert h.agent.handle("how's the code change going").startswith("Still working on it")
        assert h.agent.handle("cancel the code change") == "Stopped. My code is back the way it was."
        kind, payload = h.wait("stopped")
        assert payload["quiet"]
        assert (root / "jarvis/a.py").read_bytes() == b"x = 1\r\n"


def test_undo_by_voice():
    with project() as root, coder_setup(confirm=False):
        h = Harness(root, [writes("jarvis/a.py", b"x = 2\n", "x is 2.")])
        h.agent.handle("change your code so that x is 2")
        h.wait("done")
        reply = h.agent.handle("undo that change")
        assert "never loaded" in reply and (root / "jarvis/a.py").read_bytes() == b"x = 1\r\n"
        assert h.agent.handle("undo that change") == "There's no change of mine to undo."


def test_undo_of_a_loaded_change_offers_a_restart():
    with project() as root, coder_setup(confirm=False):
        cid = self_edit.begin("x 2")
        edit(root, "jarvis/a.py", b"x = 2\n")
        self_edit.finish(cid, "loaded")
        h = Harness(root, [])
        assert h.agent.handle("revert your last code change").endswith("Shall I restart to load my old code?")
        assert h.agent.handle("yes").startswith("Restarting now")


def test_show_changes_opens_the_diff():
    with project() as root, coder_setup(confirm=False):
        h = Harness(root, [writes("jarvis/a.py", b"x = 2\n", "x is 2.")])
        assert h.agent.handle("show me the diff") == "I haven't changed my code recently."
        h.agent.handle("change your code so that x is 2")
        h.wait("done")
        assert "a.py" in h.agent.handle("show me what you changed")
        kind, payload = h.wait("show")
        assert "+x = 2" in payload["details"]


def test_no_claude_code():
    with project():
        saved = config.CODER_CLAUDE_PATH
        config.CODER_CLAUDE_PATH = str(Path(tempfile.gettempdir()) / "no-such-claude.exe")
        try:
            assert coder.CodeAgent().handle("change your code so that x is 2") == coder.NOT_FOUND
        finally:
            config.CODER_CLAUDE_PATH = saved


if __name__ == "__main__":
    failures = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except Exception as exc:  # noqa: BLE001
                failures += 1
                print(f"FAIL {name}: {exc!r}")
    print(f"\n{failures} failed" if failures else "\nall passed")
    sys.exit(1 if failures else 0)
