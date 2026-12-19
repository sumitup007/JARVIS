"""Instant PC commands: one-shot keyboard/mouse actions that skip the brain.

"scroll down", "next tab", "zoom in", "press ctrl+t", "click", "type hello",
"go back", "minimize the window"... are recognised here and done right away
in the window you're working in, so they're instant on every brain (local
models included) and never cost a model call.

The whole utterance must match: "scroll down to the comments and summarise
them" is a real task and goes to the brain / screen agent instead.
"""

import re

from . import pc_input

_PREFIX = r"^\s*(?:(?:hey\s+|ok\s+|okay\s+)?jarvis[,\s]+)?(?:please\s+|can you\s+|could you\s+)?"
_SUFFIX = r"(?:\s+(?:for me|please|now))*[\s.!]*$"

_AMOUNTS = {"a little": 2, "a bit": 2, "a lot": 15, "all the way": 60, "once": 3, "twice": 6}

# phrase -> key combo, for shortcuts that work in browsers and most apps.
_KEYS = {
    r"(?:open\s+(?:a\s+)?)?new tab": ("ctrl+t", "New tab."),
    r"(?:go to (?:the )?)?next tab|switch tabs?": ("ctrl+tab", "Next tab."),
    r"(?:go to (?:the )?)?previous tab|last tab|prev tab": ("ctrl+shift+tab", "Previous tab."),
    r"close (?:this |the |that )?tab": ("ctrl+w", "Closed the tab."),
    r"reopen (?:the )?(?:closed |last )?tab|undo close tab": ("ctrl+shift+t", "Reopened it."),
    r"(?:open\s+(?:a\s+)?)?new window": ("ctrl+n", "New window."),
    r"refresh(?: (?:the|this) page)?|reload(?: (?:the|this) page)?": ("f5", "Refreshed."),
    r"go back|back": ("alt+left", "Going back."),
    r"go forward|forward": ("alt+right", "Going forward."),
    r"zoom in": ("ctrl+plus", "Zoomed in."),
    r"zoom out": ("ctrl+minus", "Zoomed out."),
    r"reset (?:the )?zoom|actual size": ("ctrl+0", "Zoom reset."),
    r"copy(?: that| this| it)?": ("ctrl+c", "Copied."),
    r"paste(?: it| that)?": ("ctrl+v", "Pasted."),
    r"cut(?: that| this| it)?": ("ctrl+x", "Cut."),
    r"undo(?: that)?": ("ctrl+z", "Undone."),
    r"redo(?: that)?": ("ctrl+y", "Redone."),
    r"select all": ("ctrl+a", "Selected all."),
    r"save(?: (?:it|this|the file))?": ("ctrl+s", "Saved."),
    r"find(?: on (?:the |this )?page)?|search (?:the |this )?page": ("ctrl+f", "Find is open."),
    r"scroll to (?:the )?top|go to (?:the )?top": ("ctrl+home", "Top of the page."),
    r"scroll to (?:the )?bottom|go to (?:the )?bottom": ("ctrl+end", "Bottom of the page."),
    r"page down": ("pagedown", "Page down."),
    r"page up": ("pageup", "Page up."),
    r"full ?screen|toggle full ?screen": ("f11", "Toggled full screen."),
    r"switch (?:windows?|apps?)|alt tab": ("alt+tab", "Switched windows."),
    r"show (?:the )?desktop|minimi[sz]e everything": ("win+d", "Here's the desktop."),
    r"(?:open\s+)?(?:the\s+)?start menu": ("win", "Start menu."),
    r"close (?:this |the |that )?(?:window|app)": ("alt+f4", "Closed it."),
    r"minimi[sz]e(?: (?:this|the|that))?(?: window)?": ("win+down", "Minimized."),
    r"maximi[sz]e(?: (?:this|the|that))?(?: window)?": ("win+up", "Maximized."),
    r"snap (?:this |the )?window (?:to the )?left": ("win+left", "Snapped left."),
    r"snap (?:this |the )?window (?:to the )?right": ("win+right", "Snapped right."),
    r"(?:hit |press )?escape": ("esc", "Escape."),
    r"(?:hit |press )?enter": ("enter", "Enter."),
}
_KEY_RES = [(re.compile(_PREFIX + rf"(?:{phrase}){_SUFFIX}", re.IGNORECASE), combo, reply)
            for phrase, (combo, reply) in _KEYS.items()]

_SCROLL_RE = re.compile(
    _PREFIX + r"scroll\s+(?P<dir>up|down|left|right)"
    r"(?:\s+(?P<amount>a little|a bit|a lot|all the way|once|twice|(?P<n>\d+)(?:\s+times)?))?" + _SUFFIX,
    re.IGNORECASE)
_PRESS_RE = re.compile(_PREFIX + r"(?:press|hit)\s+(?P<combo>[a-z0-9+\- ]{1,40}?)" + _SUFFIX, re.IGNORECASE)
_CLICK_RE = re.compile(_PREFIX + r"(?P<kind>double[\s-]?click|right[\s-]?click|left[\s-]?click|click)"
                       r"(?:\s+(?:here|there|it|that))?" + _SUFFIX, re.IGNORECASE)
# "type hello world" — but not "type of cheese..." questions.
_TYPE_RE = re.compile(_PREFIX + r"type\s+(?!of\b|is\b|are\b)(?:out\s+|in\s+)?(?P<text>.+?)\s*$",
                      re.IGNORECASE)
# "type a message to Sam on WhatsApp saying hi" is a task, not text to type.
_TYPE_TASK_RE = re.compile(r"\b(?:message|email|e-mail|text|reply|tweet|post|note)\b.*\b(?:to|on|in|for)\b",
                           re.IGNORECASE)
MAX_TYPED_WORDS = 15


def match(text: str):
    """A zero-argument action for `text`, or None if it isn't an instant command."""
    text = (text or "").strip()
    m = _SCROLL_RE.match(text)
    if m:
        amount = m.group("amount")
        notches = int(m.group("n")) if m.group("n") else _AMOUNTS.get((amount or "").lower(), 5)
        direction = m.group("dir").lower()
        dx = {"left": -notches, "right": notches}.get(direction, 0)
        dy = {"up": -notches, "down": notches}.get(direction, 0)
        return lambda: _scroll(dx, dy, f"Scrolling {direction}.")
    for regex, combo, reply in _KEY_RES:
        if regex.match(text):
            return lambda c=combo, r=reply: _keys(c, r)
    m = _PRESS_RE.match(text)
    if m:
        combo = re.sub(r"\s*\+\s*|\s+(?:and\s+)?", "+", m.group("combo").strip().lower())
        try:
            pc_input.parse_combo(combo)
        except pc_input.InputError:
            return None
        return lambda: _keys(combo, f"Pressed {combo.replace('+', ' ')}.")
    m = _CLICK_RE.match(text)
    if m:
        kind = m.group("kind").lower().replace("-", " ")
        button = "right" if kind.startswith("right") else "left"
        count = 2 if kind.startswith("double") else 1
        return lambda: _click(button, count)
    m = _TYPE_RE.match(text)
    if m:
        typed = m.group("text").strip().strip('"“”')
        if typed and len(typed.split()) <= MAX_TYPED_WORDS and not _TYPE_TASK_RE.search(typed):
            return lambda: _type(typed)
    return None


def _target() -> int:
    """Focus the window the user is working in (not JARVIS's dashboard)."""
    hwnd = pc_input.target_window()
    if hwnd:
        pc_input.focus_window(hwnd)
    return hwnd


def _keys(combo: str, reply: str) -> str:
    _target()
    pc_input.press(combo)
    return reply


def _scroll(dx: int, dy: int, reply: str) -> str:
    x, y = pc_input.cursor_pos()
    if pc_input.is_own_window(pc_input.window_at(x, y)):
        # The pointer is over JARVIS: scroll the middle of the working window.
        pc_input.scroll(*pc_input.window_center(_target()), dx, dy)
    else:
        pc_input.scroll(None, None, dx, dy)
    return reply


def _click(button: str, count: int) -> str:
    x, y = pc_input.cursor_pos()
    if pc_input.is_own_window(pc_input.window_at(x, y)):
        return "The pointer is over my own window, so I didn't click."
    pc_input.click(None, None, button, count)
    return {(1, "left"): "Clicked.", (2, "left"): "Double-clicked."}.get((count, button), "Right-clicked.")


def _type(text: str) -> str:
    _target()
    pc_input.type_text(text)
    return "Typed it."
