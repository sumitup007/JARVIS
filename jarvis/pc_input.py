"""Mouse and keyboard control for the screen agent and instant commands (Win32).

Everything goes through SendInput, and every event JARVIS sends carries a
marker in dwExtraInfo. InputGuard's low-level hooks use that marker to tell
JARVIS's own input apart from the user's, which drives two safety features:

* Kill switch: pressing Esc twice within a second (on the real keyboard)
  stops the running task and releases any held keys or mouse buttons.
* Pause on touch: when the user moves the mouse or types, the agent stops
  acting until they've been idle for a moment.

Coordinates are physical screen pixels, the same space PIL's ImageGrab
captures in. Qt makes the process per-monitor DPI aware; ensure_dpi_aware()
does the same when this module is used without Qt (tests, scripts).
"""

import ctypes
import ctypes.wintypes as wt
import threading
import time

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

JARVIS_TAG = 0x4A415256  # "JARV" in dwExtraInfo marks input JARVIS sent itself

# -- Win32 structures ----------------------------------------------------------

ULONG_PTR = ctypes.c_size_t
LRESULT = ctypes.c_ssize_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD),
                ("dwFlags", wt.DWORD), ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wt.DWORD), ("wParamL", wt.WORD), ("wParamH", wt.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("u", _INPUTUNION)]


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wt.DWORD), ("scanCode", wt.DWORD), ("flags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", wt.POINT), ("mouseData", wt.DWORD), ("flags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wt.WPARAM, wt.LPARAM)

user32.SendInput.argtypes = [wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wt.UINT
user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wt.HINSTANCE, wt.DWORD]
user32.SetWindowsHookExW.restype = ctypes.c_void_p
user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, wt.WPARAM, wt.LPARAM]
user32.CallNextHookEx.restype = LRESULT
user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
user32.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.VkKeyScanW.argtypes = [wt.WCHAR]
user32.VkKeyScanW.restype = ctypes.c_short
user32.MapVirtualKeyW.argtypes = [wt.UINT, wt.UINT]
user32.MapVirtualKeyW.restype = wt.UINT
kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
kernel32.GetModuleHandleW.restype = wt.HMODULE

INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0002, 0x0004
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x0008, 0x0010
MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP = 0x0020, 0x0040
MOUSEEVENTF_WHEEL, MOUSEEVENTF_HWHEEL = 0x0800, 0x1000
MOUSEEVENTF_VIRTUALDESK, MOUSEEVENTF_ABSOLUTE = 0x4000, 0x8000
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 0x0001, 0x0002, 0x0004
WHEEL_DELTA = 120

_BUTTONS = {
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
}

# Key names the agent and instant commands may use. Mac habits ("cmd",
# "option") map to their Windows equivalents.
_VK = {
    "ctrl": 0x11, "control": 0x11, "cmd": 0x11, "command": 0x11,
    "alt": 0x12, "option": 0x12, "shift": 0x10,
    "win": 0x5B, "windows": 0x5B, "super": 0x5B, "meta": 0x5B,
    "enter": 0x0D, "return": 0x0D, "esc": 0x1B, "escape": 0x1B, "tab": 0x09,
    "space": 0x20, "spacebar": 0x20, "backspace": 0x08, "delete": 0x2E, "del": 0x2E,
    "insert": 0x2D, "ins": 0x2D, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pgup": 0x21, "pagedown": 0x22, "pgdn": 0x22,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "capslock": 0x14, "printscreen": 0x2C, "prtsc": 0x2C, "menu": 0x5D, "apps": 0x5D,
    "volumeup": 0xAF, "volumedown": 0xAE, "volumemute": 0xAD, "mute": 0xAD,
    "playpause": 0xB3, "nexttrack": 0xB0, "prevtrack": 0xB1,
    "plus": 0xBB, "equals": 0xBB, "=": 0xBB, "minus": 0xBD, "-": 0xBD,
    ",": 0xBC, "comma": 0xBC, ".": 0xBE, "period": 0xBE, "/": 0xBF, "slash": 0xBF,
    ";": 0xBA, "'": 0xDE, "[": 0xDB, "]": 0xDD, "\\": 0xDC, "`": 0xC0,
    **{f"f{n}": 0x6F + n for n in range(1, 25)},
}
_EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5D, 0x2C,
             0xAD, 0xAE, 0xAF, 0xB0, 0xB1, 0xB3}
_MODIFIERS = {0x10, 0x11, 0x12, 0x5B}


class InputError(ValueError):
    """Bad key name or coordinates (the message is safe to show the model)."""


def ensure_dpi_aware() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # per-monitor; fails harmlessly if already set
    except Exception:  # noqa: BLE001
        try:
            user32.SetProcessDPIAware()
        except Exception:  # noqa: BLE001
            pass


def screen_size() -> tuple[int, int]:
    """Primary monitor size in physical pixels."""
    return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)


def cursor_pos() -> tuple[int, int]:
    pt = wt.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def _send(*inputs: INPUT) -> None:
    array = (INPUT * len(inputs))(*inputs)
    if user32.SendInput(len(inputs), array, ctypes.sizeof(INPUT)) != len(inputs):
        raise OSError(f"SendInput was blocked (error {ctypes.get_last_error()}) — "
                      "Windows refuses input into apps running as administrator "
                      "unless JARVIS runs as administrator too.")


def _mouse(flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> INPUT:
    inp = INPUT(type=INPUT_MOUSE)
    inp.u.mi = MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, JARVIS_TAG)
    return inp


def _key(vk: int = 0, scan: int = 0, flags: int = 0) -> INPUT:
    inp = INPUT(type=INPUT_KEYBOARD)
    if vk in _EXTENDED:
        flags |= KEYEVENTF_EXTENDEDKEY
    if vk and not scan:
        scan = user32.MapVirtualKeyW(vk, 0)
    inp.u.ki = KEYBDINPUT(vk, scan, flags, 0, JARVIS_TAG)
    return inp


# -- mouse -----------------------------------------------------------------------

def move(x: int, y: int) -> None:
    vx, vy = user32.GetSystemMetrics(76), user32.GetSystemMetrics(77)
    vw, vh = user32.GetSystemMetrics(78), user32.GetSystemMetrics(79)
    if not (vx <= x < vx + vw and vy <= y < vy + vh):
        raise InputError(f"({x}, {y}) is off the screen")
    # Normalized 0..65535 across the virtual desktop. Windows maps back with
    # floor(n * size / 65536), so round up to land exactly on the pixel.
    nx = -(-(x - vx) * 65536 // vw)
    ny = -(-(y - vy) * 65536 // vh)
    _send(_mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, nx, ny))


def _button(button: str) -> tuple[int, int]:
    try:
        return _BUTTONS[button]
    except KeyError:
        raise InputError(f"unknown mouse button '{button}'") from None


def click(x: int | None = None, y: int | None = None, button: str = "left", count: int = 1) -> None:
    down, up = _button(button)
    if x is not None and y is not None:
        move(x, y)
        time.sleep(0.03)
    for i in range(max(1, min(count, 3))):
        _send(_mouse(down))
        time.sleep(0.02)
        _send(_mouse(up))
        if i < count - 1:
            time.sleep(0.06)


def mouse_down(button: str = "left") -> None:
    _send(_mouse(_button(button)[0]))
    _held_buttons.add(button)


def mouse_up(button: str = "left") -> None:
    _send(_mouse(_button(button)[1]))
    _held_buttons.discard(button)


def drag(x1: int, y1: int, x2: int, y2: int, button: str = "left") -> None:
    move(x1, y1)
    time.sleep(0.05)
    mouse_down(button)
    try:
        steps = 12
        for i in range(1, steps + 1):  # gradual, so apps register a drag
            move(round(x1 + (x2 - x1) * i / steps), round(y1 + (y2 - y1) * i / steps))
            time.sleep(0.015)
        time.sleep(0.05)
    finally:
        mouse_up(button)


def scroll(x: int | None, y: int | None, dx: int = 0, dy: int = 0) -> None:
    """Scroll by wheel notches: dy > 0 scrolls down, dx > 0 scrolls right."""
    if x is not None and y is not None:
        move(x, y)
        time.sleep(0.03)
    for amount, flag, sign in ((dy, MOUSEEVENTF_WHEEL, -1), (dx, MOUSEEVENTF_HWHEEL, 1)):
        for _ in range(min(abs(int(amount)), 50)):
            _send(_mouse(flag, data=sign * (1 if amount > 0 else -1) * WHEEL_DELTA))
            time.sleep(0.015)


# -- keyboard --------------------------------------------------------------------

_held_keys: set[int] = set()
_held_buttons: set[str] = set()


def key_code(name: str) -> int:
    name = name.strip().lower()
    if name in _VK:
        return _VK[name]
    if len(name) == 1:
        code = user32.VkKeyScanW(name)
        if code != -1:
            return code & 0xFF
    raise InputError(f"unknown key '{name}'")


def parse_combo(combo: str) -> list[int]:
    """'ctrl+shift+t' -> virtual-key codes, modifiers first."""
    parts = [p for p in combo.replace(" ", "").lower().split("+") if p]
    if combo.strip().endswith("++"):  # "ctrl++" means ctrl and the plus key
        parts.append("plus")
    if not parts:
        raise InputError("no key given")
    codes = [key_code(p) for p in parts]
    return sorted(codes, key=lambda c: c not in _MODIFIERS)


def press(combo: str) -> None:
    codes = parse_combo(combo)
    _send(*[_key(c) for c in codes])
    time.sleep(0.02)
    _send(*[_key(c, flags=KEYEVENTF_KEYUP) for c in reversed(codes)])


def key_down(name: str) -> None:
    code = key_code(name)
    _send(_key(code))
    _held_keys.add(code)


def key_up(name: str) -> None:
    code = key_code(name)
    _send(_key(code, flags=KEYEVENTF_KEYUP))
    _held_keys.discard(code)


def type_text(text: str, per_char_delay: float = 0.004) -> None:
    """Type text as Unicode keystrokes (layout-independent). Newlines press
    Enter and tabs press Tab."""
    for ch in text:
        if ch == "\n":
            press("enter")
        elif ch == "\t":
            press("tab")
        elif ch == "\r":
            continue
        else:
            data = ch.encode("utf-16-le")
            units = [int.from_bytes(data[i:i + 2], "little") for i in range(0, len(data), 2)]
            _send(*[_key(0, u, KEYEVENTF_UNICODE) for u in units])
            _send(*[_key(0, u, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP) for u in units])
        if per_char_delay:
            time.sleep(per_char_delay)


def release_all() -> None:
    """Let go of every key and mouse button JARVIS is holding down."""
    for code in list(_held_keys):
        try:
            _send(_key(code, flags=KEYEVENTF_KEYUP))
        except OSError:
            pass
    _held_keys.clear()
    for button in list(_held_buttons):
        try:
            _send(_mouse(_BUTTONS[button][1]))
        except OSError:
            pass
    _held_buttons.clear()


# -- windows ---------------------------------------------------------------------

def _window_pid(hwnd: int) -> int:
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(wt.HWND(hwnd), ctypes.byref(pid))
    return pid.value


def window_title(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(wt.HWND(hwnd), buf, 512)
    return buf.value


def window_process_name(hwnd: int) -> str:
    try:
        import psutil
        return psutil.Process(_window_pid(hwnd)).name()
    except Exception:  # noqa: BLE001
        return ""


def root_window(hwnd: int) -> int:
    """The top-level window that `hwnd` belongs to."""
    return (user32.GetAncestor(wt.HWND(hwnd), 2) or hwnd) if hwnd else 0  # GA_ROOT


def is_own_window(hwnd: int) -> bool:
    return _window_pid(root_window(hwnd)) == kernel32.GetCurrentProcessId()


def window_at(x: int, y: int) -> int:
    return user32.WindowFromPoint(wt.POINT(x, y)) or 0


def _is_cloaked(hwnd: int) -> bool:
    cloaked = wt.DWORD()
    try:
        ctypes.windll.dwmapi.DwmGetWindowAttribute(wt.HWND(hwnd), 14, ctypes.byref(cloaked),
                                                   ctypes.sizeof(cloaked))
    except Exception:  # noqa: BLE001
        return False
    return bool(cloaked.value)


def top_windows() -> list[int]:
    """Visible app windows of other processes (not minimized, not tool
    windows), top of the z-order first."""
    found: list[int] = []
    own_pid = kernel32.GetCurrentProcessId()

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def visit(hwnd, _lparam):
        if (hwnd and user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd)
                and not (user32.GetWindowLongW(hwnd, -20) & 0x80)  # WS_EX_TOOLWINDOW
                and _window_pid(hwnd) != own_pid and window_title(hwnd)
                and not _is_cloaked(hwnd)):
            found.append(hwnd)
        return True

    user32.EnumWindows(visit, 0)
    return found


def target_window() -> int:
    """The window the user is working in: the foreground window, or the
    top-most app window when JARVIS's own dashboard or orb has the focus."""
    fg = user32.GetForegroundWindow()
    if fg and not is_own_window(fg) and window_title(fg):
        return fg
    windows = top_windows()
    return windows[0] if windows else 0


def window_center(hwnd: int) -> tuple[int, int]:
    """Centre of `hwnd` on the screen (the primary screen's centre if unknown)."""
    rect = wt.RECT()
    w, h = screen_size()
    if hwnd and user32.GetWindowRect(wt.HWND(hwnd), ctypes.byref(rect)):
        x = min(max((rect.left + rect.right) // 2, 0), w - 1)
        y = min(max((rect.top + rect.bottom) // 2, 0), h - 1)
        return x, y
    return w // 2, h // 2


def focus_window(hwnd: int) -> bool:
    """Bring hwnd to the foreground so keystrokes land in it."""
    if not hwnd:
        return False
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    if user32.GetForegroundWindow() == hwnd:
        return True
    fg_thread = user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), None)
    me = kernel32.GetCurrentThreadId()
    attached = bool(fg_thread and fg_thread != me and user32.AttachThreadInput(me, fg_thread, True))
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(me, fg_thread, False)
    time.sleep(0.08)
    return user32.GetForegroundWindow() == hwnd


# -- safety hooks ------------------------------------------------------------------

class InputGuard:
    """Watches the real keyboard and mouse while a task runs.

    Low-level hooks see every input event system-wide; events JARVIS sent
    itself carry JARVIS_TAG and are ignored. Only installed while a task is
    running, and the callbacks do almost nothing, so typing never lags."""

    WH_KEYBOARD_LL, WH_MOUSE_LL = 13, 14
    WM_KEYDOWN, WM_SYSKEYDOWN = 0x0100, 0x0104
    WM_LBUTTONDOWN, WM_RBUTTONDOWN = 0x0201, 0x0204
    VK_ESCAPE = 0x1B
    ESC_WINDOW_SEC = 1.0

    def __init__(self, on_kill) -> None:
        self._on_kill = on_kill
        self.last_user_input = 0.0
        self.last_user_click = 0.0
        self._last_esc = 0.0
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._ready = threading.Event()
        # Keep references: ctypes callbacks must outlive the hooks.
        self._kb_proc = HOOKPROC(self._keyboard)
        self._ms_proc = HOOKPROC(self._mouse)

    def _keyboard(self, code, wparam, lparam):
        if code >= 0:
            info = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
            if info.dwExtraInfo != JARVIS_TAG:
                now = time.monotonic()
                self.last_user_input = now
                if wparam in (self.WM_KEYDOWN, self.WM_SYSKEYDOWN) and info.vkCode == self.VK_ESCAPE:
                    if now - self._last_esc <= self.ESC_WINDOW_SEC:
                        self._last_esc = 0.0
                        threading.Thread(target=self._on_kill, daemon=True).start()
                    else:
                        self._last_esc = now
        return user32.CallNextHookEx(None, code, wparam, lparam)

    def _mouse(self, code, wparam, lparam):
        if code >= 0:
            info = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
            if info.dwExtraInfo != JARVIS_TAG and not (info.flags & 0x01):  # LLMHF_INJECTED
                now = time.monotonic()
                self.last_user_input = now
                if wparam in (self.WM_LBUTTONDOWN, self.WM_RBUTTONDOWN):
                    self.last_user_click = now
        return user32.CallNextHookEx(None, code, wparam, lparam)

    def _run(self) -> None:
        self._thread_id = kernel32.GetCurrentThreadId()
        module = kernel32.GetModuleHandleW(None)
        kb = user32.SetWindowsHookExW(self.WH_KEYBOARD_LL, self._kb_proc, module, 0)
        ms = user32.SetWindowsHookExW(self.WH_MOUSE_LL, self._ms_proc, module, 0)
        self._ready.set()
        if not kb or not ms:
            print(f"[InputGuard] hooks failed (error {ctypes.get_last_error()}); "
                  "Esc-Esc and pause-on-touch are off for this task")
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            pass
        for hook in (kb, ms):
            if hook:
                user32.UnhookWindowsHookEx(hook)

    def start(self) -> None:
        if self._thread is not None:
            return
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="input-guard")
        self._thread.start()
        self._ready.wait(2.0)

    def stop(self) -> None:
        if self._thread is None:
            return
        user32.PostThreadMessageW(self._thread_id, 0x0012, 0, 0)  # WM_QUIT
        self._thread.join(2.0)
        self._thread = None

    def user_active_within(self, seconds: float) -> bool:
        return time.monotonic() - self.last_user_input < seconds
