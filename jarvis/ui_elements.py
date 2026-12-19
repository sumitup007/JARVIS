"""Windows UI Automation: the numbered, clickable elements the screen agent sees.

Vision models are much better at "click #12" than at guessing pixel
coordinates, so each step lists the target window's interactive controls
(buttons, links, fields, menu items, tabs...) with their names and boxes,
and draws matching numbers on the screenshot.

The same elements can be operated without the mouse ("background" actions):
invoke a button, set a field's text, or move keyboard focus.

Password fields are reported as such and their contents are never read.

UI Automation is COM: an ElementReader belongs to the thread that created
it (the agent's worker thread), which must call comtypes.CoInitializeEx().
"""

from dataclasses import dataclass

import comtypes
import comtypes.client

# Property, pattern and control-type ids from UIAutomationClient.h.
_NAME, _CONTROL_TYPE, _RECT = 30005, 30003, 30001
_IS_OFFSCREEN, _IS_ENABLED, _IS_PASSWORD, _HAS_FOCUS = 30022, 30010, 30019, 30008
_INVOKE_PATTERN, _VALUE_PATTERN, _TOGGLE_PATTERN = 10000, 10002, 10015
_SELECTION_ITEM_PATTERN, _EXPAND_PATTERN = 10010, 10005
_TREE_SCOPE_DESCENDANTS = 4

CONTROL_TYPES = {
    50000: "button", 50002: "checkbox", 50003: "combo box", 50004: "text field",
    50005: "link", 50007: "list item", 50011: "menu item", 50013: "radio button",
    50015: "slider", 50016: "spinner", 50019: "tab", 50024: "tree item",
    50029: "data item", 50031: "split button", 50035: "header item", 50030: "document",
}

MAX_ELEMENTS = 120
MAX_NAME = 60


@dataclass
class Element:
    number: int
    kind: str
    name: str
    left: int
    top: int
    right: int
    bottom: int
    is_password: bool
    has_focus: bool
    raw: object  # IUIAutomationElement (only valid on the reading thread)

    @property
    def center(self) -> tuple[int, int]:
        return (self.left + self.right) // 2, (self.top + self.bottom) // 2


def _client():
    comtypes.client.GetModule("UIAutomationCore.dll")  # generates the bindings once
    from comtypes.gen import UIAutomationClient as uia_mod
    return uia_mod


class ElementReader:
    def __init__(self) -> None:
        self._uia_mod = _client()
        self._uia = comtypes.client.CreateObject(self._uia_mod.CUIAutomation,
                                                 interface=self._uia_mod.IUIAutomation)
        self._condition = self._build_condition()
        self._cache = self._uia.CreateCacheRequest()
        for prop in (_NAME, _CONTROL_TYPE, _RECT, _IS_PASSWORD, _HAS_FOCUS):
            self._cache.AddProperty(prop)
        self.elements: list[Element] = []

    def _build_condition(self):
        uia = self._uia
        kinds = None
        for control_type in CONTROL_TYPES:
            cond = uia.CreatePropertyCondition(_CONTROL_TYPE, control_type)
            kinds = cond if kinds is None else uia.CreateOrCondition(kinds, cond)
        visible = uia.CreateAndCondition(uia.CreatePropertyCondition(_IS_OFFSCREEN, False),
                                         uia.CreatePropertyCondition(_IS_ENABLED, True))
        return uia.CreateAndCondition(kinds, visible)

    def read(self, hwnd: int, screen_w: int, screen_h: int) -> list[Element]:
        """Interactive, on-screen elements of window `hwnd`, in reading order."""
        self.elements = []
        if not hwnd:
            return self.elements
        try:
            root = self._uia.ElementFromHandle(hwnd)
            found = root.FindAllBuildCache(_TREE_SCOPE_DESCENDANTS, self._condition, self._cache)
        except comtypes.COMError as exc:
            print(f"[UIA] couldn't read window elements: {exc}")
            return self.elements
        items = []
        for i in range(min(found.Length, 600)):
            el = found.GetElement(i)
            try:
                rect = el.CachedBoundingRectangle
                left, top = max(rect.left, 0), max(rect.top, 0)
                right, bottom = min(rect.right, screen_w), min(rect.bottom, screen_h)
                if right - left < 4 or bottom - top < 4:
                    continue
                kind = CONTROL_TYPES.get(el.CachedControlType, "control")
                name = " ".join((el.CachedName or "").split())[:MAX_NAME]
                if kind == "document" and not name:
                    continue
                items.append((top, left, kind, name, right, bottom,
                              bool(el.CachedIsPassword), bool(el.CachedHasKeyboardFocus), el))
            except comtypes.COMError:
                continue
        # Reading order: rows top to bottom, then left to right. Unnamed
        # elements go last so the budget is spent on ones the model can read.
        items.sort(key=lambda t: (not t[3], t[0] // 12, t[1]))
        for number, (top, left, kind, name, right, bottom, pw, focus, el) in enumerate(
                items[:MAX_ELEMENTS], 1):
            self.elements.append(Element(number, kind, name, left, top, right, bottom, pw, focus, el))
        return self.elements

    def get(self, number: int) -> Element | None:
        return next((e for e in self.elements if e.number == number), None)

    def focused_is_password(self) -> bool:
        try:
            return bool(self._uia.GetFocusedElement().CurrentIsPassword)
        except comtypes.COMError:
            return False

    def describe_point(self, x: int, y: int) -> str:
        """Names of the element at (x, y) and its two nearest ancestors — what a
        click there would hit (the label is often on a parent)."""
        names = []
        try:
            el = self._uia.ElementFromPoint(self._uia_mod.tagPOINT(x, y))
            walker = self._uia.ControlViewWalker
            for _ in range(3):
                if el is None:
                    break
                if el.CurrentName:
                    names.append(el.CurrentName)
                el = walker.GetParentElement(el)
        except comtypes.COMError:
            pass
        return " / ".join(" ".join(n.split())[:80] for n in names)

    # -- background actions (no mouse) -------------------------------------------

    def _pattern(self, element: Element, pattern_id: int, interface):
        try:
            unknown = element.raw.GetCurrentPattern(pattern_id)
            return unknown.QueryInterface(interface) if unknown else None
        except (comtypes.COMError, ValueError, AttributeError):
            return None

    def invoke(self, element: Element) -> bool:
        """Press a button/link/menu item, tick a checkbox, pick a list item."""
        m = self._uia_mod
        for pattern_id, interface, action in (
            (_INVOKE_PATTERN, m.IUIAutomationInvokePattern, "Invoke"),
            (_TOGGLE_PATTERN, m.IUIAutomationTogglePattern, "Toggle"),
            (_SELECTION_ITEM_PATTERN, m.IUIAutomationSelectionItemPattern, "Select"),
            (_EXPAND_PATTERN, m.IUIAutomationExpandCollapsePattern, "Expand"),
        ):
            pattern = self._pattern(element, pattern_id, interface)
            if pattern is not None:
                try:
                    getattr(pattern, action)()
                    return True
                except comtypes.COMError:
                    continue
        return False

    def set_text(self, element: Element, text: str) -> bool:
        pattern = self._pattern(element, _VALUE_PATTERN, self._uia_mod.IUIAutomationValuePattern)
        if pattern is None:
            return False
        try:
            pattern.SetValue(text)
            return True
        except comtypes.COMError:
            return False

    def focus(self, element: Element) -> bool:
        try:
            element.raw.SetFocus()
            return True
        except comtypes.COMError:
            return False
