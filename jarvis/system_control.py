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
import os
import shutil
from pathlib import Path

import psutil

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

# Spoken name -> ordered launch candidates. A candidate ending in ":" is a
# Windows URI (os.startfile handles those); anything else is tried on PATH
# first, then as a Start-Menu shortcut search term.
_APP_ALIASES: dict[str, list[str]] = {
    "notepad": ["notepad"],
    "calculator": ["calc"],
    "calc": ["calc"],
    "explorer": ["explorer"],
    "files": ["explorer"],
    "file explorer": ["explorer"],
    "browser": ["chrome", "msedge"],
    "chrome": ["chrome"],
    "google chrome": ["chrome"],
    "edge": ["msedge"],
    "microsoft edge": ["msedge"],
    "spotify": ["spotify"],
    "task manager": ["taskmgr"],
    "settings": ["ms-settings:"],
    "terminal": ["wt", "cmd"],
    "cmd": ["cmd"],
    "command prompt": ["cmd"],
    "paint": ["mspaint"],
    "snipping tool": ["snippingtool", "ms-screenclip:"],
}


def _start_menu_dirs() -> list[Path]:
    dirs = []
    for env_var in ("APPDATA", "PROGRAMDATA"):
        base = os.environ.get(env_var)
        if base:
            dirs.append(Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
    return [d for d in dirs if d.is_dir()]


def _find_start_menu_shortcut(name: str) -> Path | None:
    """Find the best .lnk whose file name contains `name` (case-insensitive)."""
    needle = name.lower()
    matches: list[Path] = []
    for root in _start_menu_dirs():
        for lnk in root.rglob("*.lnk"):
            stem = lnk.stem.lower()
            if needle in stem and not stem.startswith("uninstall"):
                matches.append(lnk)
    if not matches:
        return None
    # Prefer an exact name match, then the shortest (least-decorated) name.
    matches.sort(key=lambda p: (p.stem.lower() != needle, len(p.stem)))
    return matches[0]


def open_app(name: str) -> str:
    raw = (name or "").strip()
    if not raw:
        return "I need an app name to open."
    # App names only: a path, drive letter or URI could launch any file on
    # disk (e.g. something a web page got downloaded), so refuse those.
    if raw.lower() not in _APP_ALIASES and any(ch in raw for ch in "\\/:"):
        return "I can only open apps by name, not by file path or link."
    candidates = _APP_ALIASES.get(raw.lower(), [raw])
    try:
        for candidate in candidates:
            if candidate.endswith(":"):  # Windows settings/app URI
                os.startfile(candidate)
                return f"Opening {raw}."
            exe = shutil.which(candidate)
            if exe:
                os.startfile(exe)
                return f"Opening {raw}."
        for term in dict.fromkeys([raw] + candidates):  # de-duped, order kept
            shortcut = _find_start_menu_shortcut(term)
            if shortcut is not None:
                os.startfile(str(shortcut))
                return f"Opening {shortcut.stem}."
    except OSError as exc:
        return f"I found {raw} but couldn't launch it: {exc}"
    except Exception as exc:  # noqa: BLE001
        return f"Something went wrong opening {raw}: {exc}"
    return f"I couldn't find {raw} on this PC."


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
        return "Locking your screen. See you soon, sir."
    except Exception as exc:  # noqa: BLE001
        return f"I couldn't lock the screen: {exc}"
