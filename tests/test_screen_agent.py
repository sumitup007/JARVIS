"""Checks for the screen agent's logic: command parsing, request matching,
coordinate maths, zoom, guide shapes, mode limits and the safety gate.

Nothing here moves the mouse, presses keys, captures the screen or calls a
model. Run with:  python tests/test_screen_agent.py   (pytest works too)
"""

import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvis import config, instant_commands  # noqa: E402
from jarvis import screen_agent as sa  # noqa: E402
from jarvis.ui_elements import Element  # noqa: E402


class FakeReader:
    def __init__(self, elements):
        self.elements = list(elements)
        self.invoked = None
        self.filled = None

    def get(self, number):
        return next((e for e in self.elements if e.number == number), None)

    def describe_point(self, x, y):
        return ""

    def focused_is_password(self):
        return False

    def invoke(self, el):
        self.invoked = el
        return True

    def set_text(self, el, text):
        self.filled = (el, text)
        return True

    def focus(self, el):
        return True


def element(number, name="OK", kind="button", box=(100, 100, 200, 140), password=False):
    return Element(number, kind, name, *box, password, False, None)


def make_agent(*elements):
    agent = sa.ScreenAgent()
    agent._reader = FakeReader(elements)
    agent.inked = []
    agent._ink = agent.inked.extend
    agent.asked = []
    return agent


def make_shot(scale=0.5, origin=(0, 0), screen=(2560, 1440)):
    return {"scale": scale, "origin": origin, "screen": screen, "hwnd": 0, "zoom": None,
            "title": "Untitled - Notepad", "process": "notepad.exe", "elements": []}


def make_task(mode="drive"):
    return sa._Task("test task", mode, "ollama", "test-model")


def record_confirms(agent):
    agent._confirm = lambda task, question: agent.asked.append(question)


# -- parsing ---------------------------------------------------------------------

def test_parse_line_variants():
    cases = {
        "click #12": ("click", ["#12"]),
        "click (412, 88) right x2": ("click", ["412", "88", "right", "x2"]),
        '1. press #4': ("press", ["#4"]),
        'type "hello\\nworld"': ("type", ["hello\nworld"]),
        "scroll down 3": ("scroll", ["down", "3"]),
        "inspect 100 200 300 150": ("inspect", ["100", "200", "300", "150"]),
        'point #3 "Click Compose"': ("point", ["#3", "Click Compose"]),
        '`done "Opened it"`': ("done", ["Opened it"]),
    }
    for line, (verb, args) in cases.items():
        cmd = sa.parse_line(line)
        assert (cmd.verb, cmd.args) == (verb, args), line


def test_parse_reply_drops_prose():
    reply = "Sure! Here's the plan:\nclick #2\n```\ntype \"hi\"\nI hope this helps"
    assert [c.verb for c in sa.parse_reply(reply)] == ["click", "type"]


# -- recognising requests --------------------------------------------------------

def test_match_request():
    assert sa.match_request("take over and turn on dark mode in settings") == (
        "turn on dark mode in settings", config.AGENT_MODE)
    assert sa.match_request("guide me to change my wallpaper") == ("guide me to change my wallpaper", "guide")
    assert sa.match_request("show me how to pin an app")[1] == "guide"
    assert sa.match_request("dry run: send an email to bob") == ("send an email to bob", "dry-run")
    assert sa.match_request("in the background, mute the zoom call") == ("mute the zoom call", "background")
    assert sa.match_request("open youtube.com and play lofi") is not None
    for text in ("what is the weather", "computer science is hard", "open chrome",
                 "on my computer what is the weather"):
        assert sa.match_request(text) is None, text


def test_stop_and_answers():
    assert sa.match_stop("stop") and sa.match_stop("jarvis stop controlling the screen")
    assert not sa.match_stop("stop the music playing at 5")
    expected = {"yes": True, "yes please": True, "yeah go ahead": True, "send it": True,
                "no": False, "don't send it": False, "go back": None, "yes but change the text": None}
    for text, answer in expected.items():
        assert sa.match_answer(text) is answer, text


def test_instant_commands_match_without_running():
    for text in ("scroll down", "scroll up a lot", "next tab", "Jarvis, zoom in please",
                 "press ctrl+shift+t", "double click", "type hello world", "go back"):
        assert callable(instant_commands.match(text)), text
    for text in ("what type of tea is best", "scroll down to the comments and summarise them",
                 "press banana", "type a message to mom on whatsapp saying hi"):
        assert instant_commands.match(text) is None, text


# -- coordinates and zoom --------------------------------------------------------

def test_point_maps_screenshot_to_screen():
    agent = make_agent(element(5, box=(300, 200, 340, 220)))
    shot = make_shot(scale=0.5)
    assert agent._point(sa.parse_line("click 100 50"), shot) == ((200, 100), None)
    (xy, el) = agent._point(sa.parse_line("click #5"), shot)
    assert xy == (320, 210) and el.number == 5
    zoomed = make_shot(scale=2.0, origin=(1000, 500))
    assert agent._point(sa.parse_line("click 100 50"), zoomed)[0] == (1050, 525)
    for bad in ("click 6000 10", "click #99"):
        try:
            agent._point(sa.parse_line(bad), shot)
        except ValueError:
            continue
        raise AssertionError(bad)


def test_inspect_sets_zoom():
    agent = make_agent(element(4, box=(1000, 20, 1100, 60)))
    task = make_task()
    assert agent._dispatch(task, sa.parse_line("inspect 100 200 300 150"), make_shot()).startswith("ok")
    assert task.zoom == (200, 400, 800, 700) and task.end_step
    agent._dispatch(task, sa.parse_line("inspect #4"), make_shot())
    assert task.zoom == (940, 0, 1160, 120)  # padded, clipped at the top edge
    assert agent._execute(task, sa.parse_line("inspect 1 1 2 2"), make_shot()).startswith("error")


# -- modes -----------------------------------------------------------------------

def test_dry_run_plans_without_acting():
    agent = make_agent(element(2, name="Compose"))
    task = make_task("dry-run")
    assert agent._dispatch(task, sa.parse_line("click #2"), make_shot()) == "planned (dry run)"
    assert task.planned == ["click the button 'Compose'"]


def test_background_mode_limits():
    agent = make_agent(element(1, name="Save"))
    task = make_task("background")
    assert agent._dispatch(task, sa.parse_line("click 10 10"), make_shot()).startswith("refused")
    assert agent._dispatch(task, sa.parse_line('type "hello"'), make_shot()).startswith("refused")
    assert agent._dispatch(task, sa.parse_line("press #1"), make_shot()) == "ok"
    assert agent._reader.invoked.number == 1


def test_guide_shapes():
    agent = make_agent(element(3, name="Compose", box=(100, 100, 200, 140)))
    task = make_task("guide")
    agent._dispatch(task, sa.parse_line('point #3 "Click Compose"'), make_shot())
    assert agent.inked[-1] == {"type": "point", "x": 150, "y": 120, "label": "Click Compose"}
    agent._dispatch(task, sa.parse_line("highlight #3"), make_shot())
    assert agent.inked[-1] == {"type": "highlight", "x": 96, "y": 96, "w": 108, "h": 48}
    agent._dispatch(task, sa.parse_line("circle 50 60 10"), make_shot(scale=0.5, origin=(1000, 0)))
    assert agent.inked[-1] == {"type": "circle", "x": 1100.0, "y": 120.0, "r": 20.0}
    assert agent._dispatch(task, sa.parse_line("click #3"), make_shot()).startswith("refused")


# -- safety gate -----------------------------------------------------------------

def test_gate_asks_before_risky_steps():
    agent = make_agent()
    record_confirms(agent)
    task, shot = make_task(), make_shot()
    agent._guard_element(task, element(1, name="Send"), "press")
    agent._guard_element(task, element(2, name="Cancel"), "press")
    agent._guard_typing(task, "hunter2", shot, is_password=True)
    agent._guard_typing(task, "4111 1111 1111 1111", shot, is_password=False)
    agent._window_kind = lambda _shot: "messaging"
    agent._guard_keys(task, "enter", shot)
    agent._window_kind = lambda _shot: "terminal"
    agent._guard_typing(task, "del /s *\n", shot, is_password=False)
    agent._window_kind = lambda _shot: ""
    agent._guard_keys(task, "enter", shot)
    assert len(agent.asked) == 5, agent.asked
    assert "Send" in agent.asked[0] and "terminal" in agent.asked[4]


def test_confirm_waits_for_the_answer():
    for answer in (True, False):
        agent = make_agent()
        task = make_task()

        def reply():
            while agent.pending_question is None:
                time.sleep(0.01)
            agent.answer(answer)

        threading.Thread(target=reply, daemon=True).start()
        try:
            agent._confirm(task, "Send it")
            outcome = "went ahead"
        except sa._Stop:
            outcome = "stopped"
        assert outcome == ("went ahead" if answer else "stopped")
        assert task.approved is answer


def test_error_details_from_providers():
    def response(status, body):
        return SimpleNamespace(status_code=status, text=str(body), json=lambda: body)

    cases = [(response(400, {"error": {"message": "bad image"}}), "bad image"),
             (response(500, {"error": "model crashed"}), "model crashed"),
             (response(503, ["unavailable"]), "unavailable")]
    for resp, expected in cases:
        try:
            sa._raise_for(resp, "test")
        except RuntimeError as exc:
            assert expected in str(exc), exc
        else:
            raise AssertionError("no error raised")
    sa._raise_for(response(200, {}), "test")  # success: no error


def test_pick_model_respects_keys():
    saved = (config.AGENT_MODEL, config.GEMINI_API_KEY)
    try:
        config.AGENT_MODEL, config.GEMINI_API_KEY = "gemini", ""
        try:
            sa.pick_model("ollama/llama3.2:3b")
        except sa.AgentError:
            pass
        else:
            raise AssertionError("expected AgentError without a key")
        config.AGENT_MODEL, config.GEMINI_API_KEY = "auto", "test-key"
        assert sa.pick_model("gemini") == ("gemini", config.GEMINI_MODEL)
    finally:
        config.AGENT_MODEL, config.GEMINI_API_KEY = saved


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
