"""Windows system control: launch/close apps, master volume, media keys, lock.

All functions return a short plain-English sentence (they are spoken aloud by
TTS) and never raise — errors come back as sentences too, matching the
browser-tool pattern in browser_control.py.

Volume is set through the Core Audio IAudioEndpointVolume COM interface via
comtypes (already installed as a pyttsx3 dependency). pycaw is NOT installed,
so the minimal interface definitions are hand-rolled below with the official
GUIDs — only the vtable slots we actually call are given real signatures; the
rest are placeholders that keep the slot positions correct. If COM fails for
any reason, set_volume degrades gracefully to virtual volume-key events
(coarser: 2% steps, toggle-only mute) so the feature still works.

close_app refuses to touch a denylist of processes: python/pythonw (JARVIS
itself), ollama (the local brain), and core Windows system processes.
explorer.exe is ALSO denylisted by choice: killing it takes down the taskbar
and desktop shell, which is almost never what a voice command means — "close
explorer" more likely means a File Explorer *window*, and nuking the shell to
achieve that is a bad trade.
"""

import ctypes
import json
import os
import re
import shutil
import subprocess
import time
import winreg
from pathlib import Path

import psutil

from . import config

# -- virtual-key codes ------------------------------------------------------

VK_VOLUME_MUTE = 0xAD
VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF
VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_PLAY_PAUSE = 0xB3
KEYEVENTF_KEYUP = 0x0002


def _press_key(vk_code: int) -> None:
    user32 = ctypes.windll.user32
    user32.keybd_event(vk_code, 0, 0, 0)
    user32.keybd_event(vk_code, 0, KEYEVENTF_KEYUP, 0)


# -- open_app ----------------------------------------------------------------

# Spoken name -> ordered launch candidates. "@default-browser" is whatever
# browser Windows opens links with; a candidate ending in ":" is a Windows URI
# (os.startfile handles those); anything else is an executable name looked up
# on PATH and in the App Paths registry, then a Start-menu search term.
_APP_ALIASES: dict[str, list[str]] = {
    "notepad": ["notepad"],
    "calculator": ["calc"],
    "calc": ["calc"],
    "explorer": ["explorer"],
    "files": ["explorer"],
    "file explorer": ["explorer"],
    "browser": ["@default-browser", "chrome", "msedge", "firefox"],
    "web browser": ["@default-browser", "chrome", "msedge", "firefox"],
    "internet": ["@default-browser", "chrome", "msedge", "firefox"],
    "chrome": ["chrome", "Google Chrome"],
    "google chrome": ["chrome", "Google Chrome"],
    "google": ["chrome", "Google Chrome"],
    "edge": ["msedge", "Microsoft Edge"],
    "microsoft edge": ["msedge", "Microsoft Edge"],
    "firefox": ["firefox", "Firefox"],
    "mozilla firefox": ["firefox", "Firefox"],
    "brave": ["brave", "Brave"],
    "opera": ["opera", "Opera"],
    "spotify": ["spotify", "Spotify"],
    "task manager": ["taskmgr"],
    "settings": ["ms-settings:"],
    "terminal": ["wt", "cmd"],
    "cmd": ["cmd"],
    "command prompt": ["cmd"],
    "powershell": ["powershell"],
    "paint": ["mspaint"],
    "snipping tool": ["snippingtool", "ms-screenclip:"],
    "vs code": ["code", "Visual Studio Code"],
    "vscode": ["code", "Visual Studio Code"],
    "visual studio code": ["code", "Visual Studio Code"],
    "word": ["winword", "Word"],
    "microsoft word": ["winword", "Word"],
    "excel": ["excel", "Excel"],
    "microsoft excel": ["excel", "Excel"],
    "powerpoint": ["powerpnt", "PowerPoint"],
    "outlook": ["outlook", "Outlook"],
    "teams": ["ms-teams", "Teams"],
    "store": ["ms-windows-store:"],
    "microsoft store": ["ms-windows-store:"],
    "camera": ["microsoft.windows.camera:"],
    "mail": ["outlookmail:"],
    "calendar": ["outlookcal:"],
}

_START_APPS_TTL = 300.0  # seconds; installing an app shows up within 5 minutes
_start_apps: tuple[float, list[tuple[str, str]]] = (0.0, [])


def _app_path_exe(name: str) -> str | None:
    """Executable registered under App Paths — how Win+R finds chrome.exe,
    msedge.exe, winword.exe, etc. even though they aren't on PATH."""
    exe = name if name.lower().endswith(".exe") else f"{name}.exe"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}") as key:
                path = os.path.expandvars(str(winreg.QueryValue(key, None)).strip().strip('"'))
        except OSError:
            continue
        if path and os.path.isfile(path):
            return path
    return None


def default_browser_exe() -> str | None:
    """The executable Windows opens https:// links with."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"SOFTWARE\Microsoft\Windows\Shell\Associations"
                            r"\UrlAssociations\https\UserChoice") as key:
            prog_id = winreg.QueryValueEx(key, "ProgId")[0]
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf"{prog_id}\shell\open\command") as key:
            command = str(winreg.QueryValue(key, None))
    except OSError:
        return None
    match = re.match(r'\s*"([^"]+)"|\s*(\S+)', command)
    path = os.path.expandvars((match.group(1) or match.group(2))) if match else ""
    return path if path.lower().endswith(".exe") and os.path.isfile(path) else None


def _start_menu_dirs() -> list[Path]:
    dirs = []
    for env_var in ("APPDATA", "PROGRAMDATA"):
        base = os.environ.get(env_var)
        if base:
            dirs.append(Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
    return [d for d in dirs if d.is_dir()]


def _best_match(needle: str, names: list[str]) -> int | None:
    """Index of the best name containing `needle` as whole words: an exact
    match first, then the shortest (least-decorated) name."""
    pattern = re.compile(rf"(?<![a-z0-9]){re.escape(needle.lower())}(?![a-z0-9])")
    hits = [i for i, n in enumerate(names)
            if pattern.search(n.lower()) and not n.lower().startswith("uninstall")]
    if not hits:
        return None
    return min(hits, key=lambda i: (names[i].lower() != needle.lower(), len(names[i])))


def _find_start_menu_shortcut(name: str) -> Path | None:
    shortcuts = [lnk for root in _start_menu_dirs() for lnk in root.rglob("*.lnk")]
    best = _best_match(name, [lnk.stem for lnk in shortcuts])
    return shortcuts[best] if best is not None else None


def _installed_start_apps() -> list[tuple[str, str]]:
    """(name, AppUserModelID) for every app in the Start menu, including
    Microsoft Store apps that have no .lnk file. Cached: it takes ~1 s."""
    global _start_apps
    stamp, apps = _start_apps
    if time.time() - stamp < _START_APPS_TTL:
        return apps
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress"],
            capture_output=True, text=True, timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW,
        ).stdout.strip()
        data = json.loads(out) if out else []
        if isinstance(data, dict):
            data = [data]
        apps = [(d["Name"], d["AppID"]) for d in data if d.get("Name") and d.get("AppID")]
    except Exception:  # noqa: BLE001
        apps = []
    _start_apps = (time.time(), apps)
    return apps


def _find_start_app(name: str) -> tuple[str, str] | None:
    apps = _installed_start_apps()
    best = _best_match(name, [n for n, _ in apps])
    return apps[best] if best is not None else None


def find_app(name: str) -> tuple[str, list[str] | str] | None:
    """Work out how to launch `name` without launching it.

    Returns (display name, target): target is an argv list for Popen, or a
    string for os.startfile (URIs and .lnk shortcuts). None if not found.
    """
    raw = (name or "").strip()
    if not raw:
        return None
    candidates = _APP_ALIASES.get(raw.lower(), [raw])
    for candidate in candidates:
        if candidate == "@default-browser":
            exe = default_browser_exe()
            if exe:
                return Path(exe).stem.replace("msedge", "Edge").title(), [exe]
            continue
        if candidate.endswith(":"):  # Windows settings/app URI
            return raw, candidate
        # App Paths first: it names the real .exe, where PATH can hold a
        # console wrapper (VS Code's bin\code.cmd flashes a terminal).
        exe = _app_path_exe(candidate) or shutil.which(candidate)
        if exe:
            return raw, [exe]
    for term in dict.fromkeys([raw] + [c for c in candidates if not c.startswith("@")]):
        shortcut = _find_start_menu_shortcut(term)
        if shortcut is not None:
            return shortcut.stem, str(shortcut)
        app = _find_start_app(term)
        if app is not None:
            app_name, app_id = app
            return app_name, ["explorer.exe", f"shell:AppsFolder\\{app_id}"]
    return None


def _launch(target: list[str] | str) -> None:
    if isinstance(target, str):
        os.startfile(target)
    else:
        # Detached, so closing JARVIS doesn't take the app down with it.
        subprocess.Popen(target, close_fds=True,
                         creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)


def open_app(name: str) -> str:
    raw = (name or "").strip()
    if not raw:
        return "I need an app name to open."
    # App names only: a path, drive letter or URI could launch any file on
    # disk (e.g. something a web page got downloaded), so refuse those.
    if raw.lower() not in _APP_ALIASES and any(ch in raw for ch in "\\/:"):
        return "I can only open apps by name, not by file path or link."
    try:
        found = find_app(raw)
        if found is None:
            return f"I couldn't find {raw} on this PC."
        label, target = found
        _launch(target)
        return f"Opening {label}."
    except OSError as exc:
        return f"I found {raw} but couldn't launch it: {exc}"
    except Exception as exc:  # noqa: BLE001
        return f"Something went wrong opening {raw}: {exc}"


# "open chrome", "jarvis, launch spotify please", "can you open the browser".
# Deliberately narrow: one app, no websites/files ("open youtube.com" and
# "open chrome and search for cats" go to the brain, which has browser tools).
_OPEN_RE = re.compile(
    r"^\s*(?:(?:hey\s+|ok\s+|okay\s+)?jarvis[,\s]+)?"
    r"(?:please\s+|can you\s+|could you\s+|would you\s+|will you\s+)?"
    r"(?:open|launch|fire up|boot up)\s+(?:up\s+)?(?:the\s+|my\s+|a\s+|an\s+)?"
    r"(?P<app>[a-z0-9][a-z0-9 +&'\-]*?)"
    r"(?:\s+(?:app|application|program))?(?:\s+for me)?(?:,?\s+please)?[\s.!?]*$",
    re.IGNORECASE,
)
_NOT_APPS = {"dashboard", "system performance", "performance dashboard", "notes", "my notes",
             "reminders", "memory", "it", "that", "this", "them", "door", "window"}


def match_open_request(text: str) -> str | None:
    """App name if `text` is just a request to open one app, else None."""
    match = _OPEN_RE.match(text or "")
    if not match:
        return None
    app = match.group("app").strip()
    if app.lower() in _NOT_APPS or re.search(r"\b(?:and|then|to|with|in|on|at)\b", app, re.I):
        return None
    return app


# -- close_app ---------------------------------------------------------------

# Process stems (name minus .exe) that close_app must never touch. Includes
# explorer — see the module docstring for why the shell is protected.
_DENYLIST = {
    "python", "pythonw", "py", "ollama", "ollama app",
    "explorer",
    "system", "registry", "memory compression", "smss", "csrss", "wininit",
    "winlogon", "services", "lsass", "svchost", "dwm", "conhost", "audiodg",
    "fontdrvhost", "sihost", "taskhostw", "ctfmon", "runtimebroker",
    "searchhost", "searchindexer", "startmenuexperiencehost",
    "shellexperiencehost", "textinputhost", "ntoskrnl", "idle",
    # JARVIS's own dashboard renderer (QtWebEngine) and WebView2 hosts used
    # by Windows UI — closing these breaks JARVIS or the shell.
    "qtwebengineprocess", "msedgewebview2",
}


def close_app(name: str, force: bool = False) -> str:
    """Close every process of one app. Exact process names win; a partial
    match is used only when it points at a single app, otherwise the caller
    is asked which one (so "close code" can't take out unrelated apps).

    Note: on Windows psutil's terminate() ends the process immediately, so
    unsaved work in that app is lost either way; `force` additionally kills
    anything still alive after 3 seconds."""
    needle = (name or "").strip().lower()
    if needle.endswith(".exe"):
        needle = needle[:-4]
    if not needle:
        return "I need an app name to close."

    protected_pids = {os.getpid()}
    try:
        protected_pids.update(p.pid for p in psutil.Process().children(recursive=True))
    except psutil.Error:
        pass

    exact: list[psutil.Process] = []
    partial: list[psutil.Process] = []
    denied: set[str] = set()
    for proc in psutil.process_iter(["pid", "name"]):
        proc_name = (proc.info["name"] or "").lower()
        stem = proc_name[:-4] if proc_name.endswith(".exe") else proc_name
        if needle not in stem:
            continue
        if stem in _DENYLIST or proc.info["pid"] in protected_pids:
            denied.add(proc_name)
        elif stem == needle:
            exact.append(proc)
        else:
            partial.append(proc)

    matched = exact
    if not matched and partial:
        names = sorted({(p.info["name"] or "") for p in partial})
        if len(names) > 1:
            listing = ", ".join(names[:6]) + (" and more" if len(names) > 6 else "")
            return f"Several apps match '{name}': {listing}. Which one should I close?"
        matched = partial

    if not matched:
        if denied:
            return f"I won't close {name}, that's a protected process."
        return f"I don't see {name} running."

    closed = 0
    for proc in matched:
        try:
            proc.terminate()
            closed += 1
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

    if force:
        _, alive = psutil.wait_procs(matched, timeout=3)
        for proc in alive:
            try:
                proc.kill()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass

    if closed == 0:
        return f"I found {name} but wasn't allowed to close it."
    verb = "Force-closed" if force else "Closed"
    count = "" if closed == 1 else f" ({closed} processes)"
    return f"{verb} {name}{count}."


# -- set_volume (Core Audio COM, keybd_event fallback) -------------------------

_com_interfaces = None  # built once on first use


def _build_com_interfaces():
    """Define the minimal Core Audio interfaces we need, pycaw-style."""
    global _com_interfaces
    if _com_interfaces is not None:
        return _com_interfaces

    from ctypes import HRESULT, POINTER, c_float
    from ctypes.wintypes import BOOL, DWORD, UINT

    from comtypes import COMMETHOD, GUID, IUnknown

    class IAudioEndpointVolume(IUnknown):
        _iid_ = GUID("{5CDF2C82-841E-4546-9722-0CF74078229A}")
        _methods_ = (
            # Placeholders are never called; they only pin vtable slot order.
            COMMETHOD([], HRESULT, "RegisterControlChangeNotify"),
            COMMETHOD([], HRESULT, "UnregisterControlChangeNotify"),
            COMMETHOD([], HRESULT, "GetChannelCount",
                      (["out", "retval"], POINTER(UINT), "pnChannelCount")),
            COMMETHOD([], HRESULT, "SetMasterVolumeLevel",
                      (["in"], c_float, "fLevelDB"),
                      (["in"], POINTER(GUID), "pguidEventContext")),
            COMMETHOD([], HRESULT, "SetMasterVolumeLevelScalar",
                      (["in"], c_float, "fLevel"),
                      (["in"], POINTER(GUID), "pguidEventContext")),
            COMMETHOD([], HRESULT, "GetMasterVolumeLevel",
                      (["out", "retval"], POINTER(c_float), "pfLevelDB")),
            COMMETHOD([], HRESULT, "GetMasterVolumeLevelScalar",
                      (["out", "retval"], POINTER(c_float), "pfLevel")),
            COMMETHOD([], HRESULT, "SetChannelVolumeLevel"),
            COMMETHOD([], HRESULT, "SetChannelVolumeLevelScalar"),
            COMMETHOD([], HRESULT, "GetChannelVolumeLevel"),
            COMMETHOD([], HRESULT, "GetChannelVolumeLevelScalar"),
            COMMETHOD([], HRESULT, "SetMute",
                      (["in"], BOOL, "bMute"),
                      (["in"], POINTER(GUID), "pguidEventContext")),
            COMMETHOD([], HRESULT, "GetMute",
                      (["out", "retval"], POINTER(BOOL), "pbMute")),
        )

    class IMMDevice(IUnknown):
        _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
        _methods_ = (
            COMMETHOD([], HRESULT, "Activate",
                      (["in"], POINTER(GUID), "iid"),
                      (["in"], DWORD, "dwClsCtx"),
                      (["in"], POINTER(DWORD), "pActivationParams"),
                      (["out", "retval"], POINTER(POINTER(IUnknown)), "ppInterface")),
        )

    class IMMDeviceEnumerator(IUnknown):
        _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
        _methods_ = (
            COMMETHOD([], HRESULT, "EnumAudioEndpoints"),  # placeholder
            COMMETHOD([], HRESULT, "GetDefaultAudioEndpoint",
                      (["in"], DWORD, "dataFlow"),
                      (["in"], DWORD, "role"),
                      (["out", "retval"], POINTER(POINTER(IMMDevice)), "ppDevice")),
        )

    clsid_enumerator = GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
    _com_interfaces = (clsid_enumerator, IMMDeviceEnumerator, IAudioEndpointVolume)
    return _com_interfaces


def _get_master_volume():
    """Return a live IAudioEndpointVolume pointer for the default speakers."""
    from ctypes import POINTER, cast

    import comtypes

    clsid, IMMDeviceEnumerator, IAudioEndpointVolume = _build_com_interfaces()
    try:
        comtypes.CoInitialize()
    except OSError:
        pass  # thread already initialized in a different apartment mode
    enumerator = comtypes.CoCreateInstance(
        clsid, IMMDeviceEnumerator, comtypes.CLSCTX_INPROC_SERVER
    )
    device = enumerator.GetDefaultAudioEndpoint(0, 1)  # eRender, eMultimedia
    interface = device.Activate(
        IAudioEndpointVolume._iid_, comtypes.CLSCTX_ALL, None
    )
    return cast(interface, POINTER(IAudioEndpointVolume))


def set_volume(level: int | None = None, direction: str | None = None,
               mute: bool | None = None) -> str:
    try:
        volume = _get_master_volume()
        if mute is True:
            volume.SetMute(1, None)
            return "Muted."
        if mute is False:
            volume.SetMute(0, None)
            return "Unmuted."
        if level is not None:
            percent = max(0, min(100, int(level)))
            volume.SetMasterVolumeLevelScalar(percent / 100.0, None)
            volume.SetMute(0, None)
            return f"Volume set to {percent} percent."
        if direction in ("up", "down"):
            step = 0.10 if direction == "up" else -0.10
            new_level = max(0.0, min(1.0, volume.GetMasterVolumeLevelScalar() + step))
            volume.SetMasterVolumeLevelScalar(new_level, None)
            if direction == "up":
                volume.SetMute(0, None)
            return f"Volume {direction} to {round(new_level * 100)} percent."
        state = " and muted" if volume.GetMute() else ""
        return f"Volume is at {round(volume.GetMasterVolumeLevelScalar() * 100)} percent{state}."
    except Exception:  # noqa: BLE001 — COM unavailable; degrade to media keys
        return _set_volume_via_keys(level, direction, mute)


def _set_volume_via_keys(level: int | None, direction: str | None,
                         mute: bool | None) -> str:
    """Fallback: virtual volume keys. Each press moves volume by 2 of 100."""
    try:
        if mute is not None:
            # The VK key can only toggle and this fallback can't read the
            # current state — be honest instead of claiming "Muted"/"Unmuted".
            _press_key(VK_VOLUME_MUTE)
            return "I pressed the mute toggle — the audio interface isn't available to confirm the state."
        if level is not None:
            percent = max(0, min(100, int(level)))
            for _ in range(50):
                _press_key(VK_VOLUME_DOWN)
            for _ in range(round(percent / 2)):
                _press_key(VK_VOLUME_UP)
            return f"Volume set to about {percent} percent."
        if direction in ("up", "down"):
            key = VK_VOLUME_UP if direction == "up" else VK_VOLUME_DOWN
            for _ in range(5):  # 5 presses x 2 = ~10 percent
                _press_key(key)
            return f"Volume {direction}."
        return "Tell me a volume level, a direction, or mute."
    except Exception as exc:  # noqa: BLE001
        return f"I couldn't change the volume: {exc}"


# -- media_control -------------------------------------------------------------

_MEDIA_ACTIONS = {
    "play_pause": (VK_MEDIA_PLAY_PAUSE, "Toggled play/pause."),
    "play": (VK_MEDIA_PLAY_PAUSE, "Toggled play/pause."),
    "pause": (VK_MEDIA_PLAY_PAUSE, "Toggled play/pause."),
    "next": (VK_MEDIA_NEXT_TRACK, "Skipping to the next track."),
    "next_track": (VK_MEDIA_NEXT_TRACK, "Skipping to the next track."),
    "previous": (VK_MEDIA_PREV_TRACK, "Going back to the previous track."),
    "previous_track": (VK_MEDIA_PREV_TRACK, "Going back to the previous track."),
    "prev": (VK_MEDIA_PREV_TRACK, "Going back to the previous track."),
}


def media_control(action: str) -> str:
    entry = _MEDIA_ACTIONS.get((action or "").strip().lower())
    if entry is None:
        return f"I don't know the media action '{action}'. Try play_pause, next, or previous."
    try:
        _press_key(entry[0])
        return entry[1]
    except Exception as exc:  # noqa: BLE001
        return f"I couldn't send that media key: {exc}"


# -- lock_screen ----------------------------------------------------------------

def lock_screen() -> str:
    try:
        if not ctypes.windll.user32.LockWorkStation():
            return "Windows refused to lock the workstation."
        return f"Locking your screen. See you soon, {config.USER_NAME}."
    except Exception as exc:  # noqa: BLE001
        return f"I couldn't lock the screen: {exc}"
