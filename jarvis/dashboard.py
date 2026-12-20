"""JARVIS HUD dashboard: an HTML/CSS/JS panel (jarvis/web/dashboard.html)
hosted in a QWebEngineView, fed real data from Python via runJavaScript.
"""

import datetime
import json
import os
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psutil
from PyQt6.QtCore import QObject, Qt, QTimer, QUrl, pyqtSignal, pyqtSlot
from PyQt6.QtWebChannel import QWebChannel
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWidgets import QVBoxLayout, QWidget

from . import ai_usage, config, downloads, duplex, speech, version, weather

HTML_PATH = Path(__file__).resolve().parent / "web" / "dashboard.html"
RELEASE_NOTES_PATH = Path(__file__).resolve().parent.parent / "docs" / "RELEASE_NOTES.md"

FAST_REFRESH_MS = 1000  # clock, CPU/mem/net, disk activity
VOICE_REFRESH_MS = 100  # who's speaking + the mic level (the HUD's waveform)
SLOW_REFRESH_MS = 4000  # top processes, projects, subsystems, disk space
OPENAI_USAGE_REFRESH_MS = 30000  # external network call — don't hammer it
WEATHER_REFRESH_MS = 15 * 60 * 1000  # weather doesn't change fast; avoid hammering the API
OLLAMA_TAGS_REFRESH_SEC = 30  # installed-model list for the brain pills


def _gb(num_bytes: float) -> float:
    return num_bytes / (1024**3)


def _gpu_stats() -> dict | None:
    try:
        res = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=utilization.gpu,temperature.gpu,memory.used,memory.total,name",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=1,
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        parts = [p.strip() for p in res.stdout.strip().splitlines()[0].split(",")]
        if len(parts) >= 5:
            return {
                "gpu_util": float(parts[0]),
                "gpu_temp": float(parts[1]),
                "gpu_mem_used": float(parts[2]),
                "gpu_mem_total": float(parts[3]),
                "gpu_name": ",".join(parts[4:]).replace("NVIDIA GeForce ", ""),
            }
    except Exception:
        pass
    return None


def _memory_breakdown() -> dict:
    """Who is using RAM and VRAM, in GB. Slow-tick only (process scan + an
    Ollama HTTP call). The page derives "other apps" and "free" from these
    plus the fast-tick totals, so the bars stay live between slow ticks."""
    ram, vram = [], []

    # The local image model, only if it's already loaded (never import torch
    # here). With CPU offload its weights live in JARVIS's own RAM and use VRAM
    # only while a picture is being drawn.
    image_ram = image_vram = 0
    try:
        import sys
        image_gen = sys.modules.get("jarvis.image_gen")
        if image_gen is not None and getattr(image_gen, "_local_pipe", None) is not None:
            image_ram = getattr(image_gen, "_local_weights_bytes", 0)
            image_vram = sys.modules["torch"].cuda.memory_reserved()
    except Exception:  # noqa: BLE001
        pass

    # RAM: JARVIS itself (incl. its QtWebEngine helper processes) and Ollama.
    try:
        me = psutil.Process()
        procs = [me] + me.children(recursive=True)
        jarvis_bytes = sum(_safe_rss(p) for p in procs)
        image_ram = min(image_ram, jarvis_bytes)  # part of JARVIS's own memory
        ram.append({"label": "JARVIS", "gb": round(_gb(jarvis_bytes - image_ram), 2), "kind": "jarvis"})
        if image_ram:
            ram.append({"label": "Image model", "gb": round(_gb(image_ram), 2), "kind": "image"})
    except Exception:  # noqa: BLE001
        pass
    ollama_bytes = 0
    for proc in psutil.process_iter(["name"]):
        if (proc.info.get("name") or "").lower().startswith("ollama"):
            ollama_bytes += _safe_rss(proc)
    if ollama_bytes:
        ram.append({"label": "Ollama", "gb": round(_gb(ollama_bytes), 2), "kind": "ollama"})

    # VRAM: each model Ollama has loaded (plus how much spilled to system RAM).
    try:
        import httpx
        resp = httpx.get(f"{config.OLLAMA_HOST}/api/ps", timeout=0.4)
        for m in resp.json().get("models", []):
            size, in_vram = m.get("size", 0), m.get("size_vram", 0)
            spill = size - in_vram
            label = m.get("name", "model")
            if spill > 256 * 1024**2:
                label += f" (+{_gb(spill):.1f} GB in RAM)"
            vram.append({"label": label, "gb": round(_gb(in_vram), 2), "kind": "model"})
    except Exception:  # noqa: BLE001 — Ollama down/absent
        pass

    if image_vram >= 0.05 * 1024**3:
        vram.append({"label": "Image model", "gb": round(_gb(image_vram), 2), "kind": "image"})

    return {"ram": ram, "vram": vram}


MAX_DRIVES = 6  # keeps the telemetry card a sensible height


def _volume_label(root: str) -> str:
    """The drive's name as Explorer shows it ("Windows", "Data"), or ""."""
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(261)
        if ctypes.windll.kernel32.GetVolumeInformationW(root, buf, len(buf), None, None, None, None, 0):
            return buf.value.strip()
    except Exception:  # noqa: BLE001 — the drive went away
        pass
    return ""


def _disk_drives() -> list[dict]:
    """Space on each local drive, in GB. Slow-tick only: a USB drive can take
    a moment to answer. Network drives are skipped (psutil's default), and so
    are optical drives and card readers / USB slots with nothing in them."""
    system_drive = os.environ.get("SystemDrive", "C:").upper()
    drives, seen = [], set()
    for part in psutil.disk_partitions(all=False):
        opts = set(part.opts.split(","))
        # Windows reports rw/ro only for a volume it could read: an empty
        # card reader is just "removable", and asking for its usage fails.
        if "cdrom" in opts or not opts & {"rw", "ro"}:
            continue
        try:
            usage = psutil.disk_usage(part.mountpoint)
        except OSError:
            continue
        if not usage.total or (usage.total, usage.used) in seen:  # a subst'd letter
            continue
        seen.add((usage.total, usage.used))
        drive = part.device.rstrip("\\/").upper()  # "C:"
        drives.append({
            "drive": drive,
            "label": _volume_label(part.mountpoint),
            "fs": part.fstype,
            "system": drive == system_drive,
            "removable": "removable" in opts,
            "used_gb": round(_gb(usage.used), 1),
            "free_gb": round(_gb(usage.free), 1),
            "total_gb": round(_gb(usage.total), 1),
            "pct": usage.percent,
        })
    return drives[:MAX_DRIVES]


def _disk_io():
    """System-wide disk read/write byte counters, or None if Windows has none."""
    try:
        return psutil.disk_io_counters()
    except Exception:  # noqa: BLE001 — no physical disks / counters disabled
        return None


def _safe_rss(proc) -> int:
    try:
        return proc.memory_info().rss
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return 0


class DashboardBridge(QObject):
    """Exposed to the page's JS as `window.jarvisBridge` via QWebChannel."""

    reply_ready = pyqtSignal(str)
    transcript_ready = pyqtSignal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.command_handler = None  # set by main.py once the brain exists
        self.backend_handler = None  # set by main.py once the brain exists
        self.notifications_read_handler = None  # set by SystemDashboard itself

    @pyqtSlot()
    def mark_notifications_read(self) -> None:
        if self.notifications_read_handler is not None:
            self.notifications_read_handler()

    @pyqtSlot(str)
    def submit_command(self, text: str) -> None:
        if self.command_handler is None:
            self.reply_ready.emit("JARVIS isn't ready yet.")
            return
        self.command_handler(text)

    @pyqtSlot(str)
    def set_backend(self, name: str) -> None:
        if self.backend_handler is None:
            self.reply_ready.emit("JARVIS isn't ready yet.")
            return
        self.backend_handler(name)

    @pyqtSlot(str)
    def retry_download(self, task_id: str) -> None:
        downloads.manager.retry(task_id)

    @pyqtSlot(str)
    def dismiss_download(self, task_id: str) -> None:
        downloads.manager.dismiss(task_id)


class SystemDashboard(QWidget):
    open_requested = pyqtSignal()
    visibility_changed = pyqtSignal(bool)

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("JARVIS — Dashboard")
        self.setWindowFlags(Qt.WindowType.Window)  # NOT always-on-top

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._view = QWebEngineView()
        layout.addWidget(self._view)

        self.bridge = DashboardBridge(self)
        self._channel = QWebChannel(self)
        self._channel.registerObject("bridge", self.bridge)
        self._view.page().setWebChannel(self._channel)
        self._view.load(QUrl.fromLocalFile(str(HTML_PATH)))

        self._brain = None
        self._voice_activation = None
        self._reminder_store = None
        self._jarvis_state = "idle"
        self._last_backend = "—"
        self._last_activation = "—"
        self._last_error: str | None = None

        self._prev_net = psutil.net_io_counters()
        self._prev_disk_io = _disk_io()
        self._prev_net_time = time.time()
        self._proc_cache: dict[int, psutil.Process] = {}
        self._openai_usage_cache = {"available": False, "note": "not checked yet"}
        self._weather_cache = {"available": False, "note": "not checked yet"}
        self._mem_breakdown: dict | None = None
        self._disks: list[dict] | None = None
        self._gpu_cache: dict | None = None
        self._projects_cache: list[dict] | None = None

        # Everything that can block (network calls, nvidia-smi, git) runs on
        # this pool and only updates the caches above; the 1 s UI tick just
        # reads them. Blocking the Qt main thread would also stall hotkeys,
        # the reminder sweep, and screenshot/clipboard requests.
        self._pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="dashboard")
        self._in_flight: set[str] = set()
        self._in_flight_lock = threading.Lock()

        # Notifications center (bell in the HUD top bar). Session-scoped list;
        # the "What's new" entry carries the full release notes as its body.
        self._notifications: list[dict] = []
        self._notification_seq = 0
        self.bridge.notifications_read_handler = self._mark_notifications_read
        self.add_notification(
            f"What's new in JARVIS {version.version_string()}",
            body=self._load_release_notes(),
            kind="release",
        )

        self.open_requested.connect(self._show_and_raise)

        self._fast_timer = QTimer(self)
        self._fast_timer.timeout.connect(self._push_update)
        self._fast_timer.start(FAST_REFRESH_MS)

        # Runs only while the dashboard is on screen (see showEvent/hideEvent).
        self._voice_timer = QTimer(self)
        self._voice_timer.timeout.connect(self._push_voice)

        self._openai_timer = QTimer(self)
        self._openai_timer.timeout.connect(self._refresh_openai_usage)
        self._openai_timer.start(OPENAI_USAGE_REFRESH_MS)
        self._refresh_openai_usage()

        self._weather_timer = QTimer(self)
        self._weather_timer.timeout.connect(self._refresh_weather)
        self._weather_timer.start(WEATHER_REFRESH_MS)
        self._refresh_weather()

        self._slow_tick_counter = 0

    def attach(self, brain, voice_activation, reminder_store=None) -> None:
        """Wire in the live Brain/VoiceActivationListener/ReminderStore for status widgets."""
        self._brain = brain
        self._voice_activation = voice_activation
        self._reminder_store = reminder_store

    def request_open(self) -> None:
        """Thread-safe: call from any thread to show/raise the dashboard."""
        self.open_requested.emit()

    def _show_and_raise(self) -> None:
        self.showMaximized()
        self.raise_()
        self.activateWindow()

    def showEvent(self, event) -> None:  # noqa: N802, ANN001
        super().showEvent(event)
        # Polling is paused while hidden; resume and refresh right away.
        if not self._fast_timer.isActive():
            self._fast_timer.start(FAST_REFRESH_MS)
            self._push_update()
        if not self._voice_timer.isActive():
            self._voice_timer.start(VOICE_REFRESH_MS)
        self.visibility_changed.emit(True)

    def hideEvent(self, event) -> None:  # noqa: N802, ANN001
        super().hideEvent(event)
        self._fast_timer.stop()  # nothing to draw; don't run nvidia-smi/git every second
        self._voice_timer.stop()
        self.visibility_changed.emit(False)

    def shutdown(self) -> None:
        """Stop polling and drop queued background refreshes (app quit)."""
        self._fast_timer.stop()
        self._voice_timer.stop()
        self._pool.shutdown(wait=False, cancel_futures=True)

    # -- Background refresh -------------------------------------------------

    def _refresh_async(self, key: str, fn, on_result) -> None:
        """Run `fn` on the pool unless a `key` refresh is already running;
        `on_result(value)` stores the result (a plain attribute assignment,
        safe from the worker thread). Exceptions keep the previous value."""
        with self._in_flight_lock:
            if key in self._in_flight:
                return
            self._in_flight.add(key)

        def done(future) -> None:
            try:
                on_result(future.result())
            except Exception:  # noqa: BLE001 — keep the last good value
                pass
            finally:
                with self._in_flight_lock:
                    self._in_flight.discard(key)

        try:
            self._pool.submit(fn).add_done_callback(done)
        except RuntimeError:  # pool already shut down (app quitting)
            with self._in_flight_lock:
                self._in_flight.discard(key)

    # -- JARVIS status, pushed in from main.py (main thread only) -----------

    def set_jarvis_state(self, state: str) -> None:
        self._jarvis_state = state

    def set_last_backend(self, backend: str) -> None:
        self._last_backend = backend

    def set_last_activation(self, method: str) -> None:
        self._last_activation = method

    def set_last_error(self, message: str | None) -> None:
        self._last_error = message

    # -- Notifications center -------------------------------------------------

    @staticmethod
    def _load_release_notes() -> str:
        try:
            text = RELEASE_NOTES_PATH.read_text(encoding="utf-8")
        except OSError:
            return "Release notes file not found (docs/RELEASE_NOTES.md)."
        # Image links are written relative to docs/ (so they render on GitHub);
        # the HUD page lives at jarvis/web/, so rewrite them to absolute
        # file:// URLs for the in-app markdown view.
        docs_url = RELEASE_NOTES_PATH.parent.as_uri()
        return text.replace("](img/", f"]({docs_url}/img/")

    def add_notification(self, title: str, body: str = "", kind: str = "info") -> None:
        """Main-thread only (all current callers are). kind: release|reminder|error|info."""
        self._notification_seq += 1
        self._notifications.insert(0, {
            "id": self._notification_seq,
            "time": datetime.datetime.now().strftime("%I:%M %p"),
            "title": title,
            "body": body,
            "kind": kind,
            "read": False,
        })
        del self._notifications[50:]  # keep the panel bounded

    def show_text(self, title: str, body: str) -> None:
        """Main thread: open the dashboard with `body` in its text viewer (the
        same one notification bodies open in)."""
        self._show_and_raise()
        script = f"openNotesModal({json.dumps(title)}, {json.dumps(body)}, false);"
        self._view.page().runJavaScript(script)

    def _mark_notifications_read(self) -> None:
        for item in self._notifications:
            item["read"] = True

    def set_live_transcript(self, text: str) -> None:
        """Mirror in-progress speech recognition into the command line's input box."""
        script = f"var el = document.getElementById('cmd-input'); if (el) el.value = {json.dumps(text)};"
        self._view.page().runJavaScript(script)

    def push_transcript(self, text: str) -> None:
        """Log what the user said (voice turn) into the command line's reply feed."""
        self.set_live_transcript("")
        self.bridge.transcript_ready.emit(text)

    # -- Data gathering ---------------------------------------------------

    def _refresh_openai_usage(self) -> None:
        self._refresh_async("openai_usage", ai_usage.fetch_openai_usage,
                            lambda v: setattr(self, "_openai_usage_cache", v))

    def _refresh_weather(self) -> None:
        self._refresh_async("weather", weather.fetch_weather,
                            lambda v: setattr(self, "_weather_cache", v))

    def _push_update(self) -> None:
        self._slow_tick_counter += 1
        do_slow = self._slow_tick_counter % (SLOW_REFRESH_MS // FAST_REFRESH_MS) == 0

        now = datetime.datetime.now()
        now_t = time.time()

        cpu = psutil.cpu_percent(interval=None)
        vm = psutil.virtual_memory()

        net = psutil.net_io_counters()
        elapsed = max(now_t - self._prev_net_time, 0.001)
        up_kbps = (net.bytes_sent - self._prev_net.bytes_sent) / elapsed / 1024
        down_kbps = (net.bytes_recv - self._prev_net.bytes_recv) / elapsed / 1024
        disk_io, prev_io = _disk_io(), self._prev_disk_io
        read_mbps = write_mbps = 0.0
        if disk_io is not None and prev_io is not None:
            read_mbps = max(disk_io.read_bytes - prev_io.read_bytes, 0) / elapsed / 1024**2
            write_mbps = max(disk_io.write_bytes - prev_io.write_bytes, 0) / elapsed / 1024**2
        self._prev_net, self._prev_disk_io, self._prev_net_time = net, disk_io, now_t

        self._refresh_async("gpu", _gpu_stats, lambda v: setattr(self, "_gpu_cache", v))
        gpu = self._gpu_cache
        swap = psutil.swap_memory()
        if do_slow or self._mem_breakdown is None:
            self._refresh_async("mem_breakdown", _memory_breakdown,
                                lambda v: setattr(self, "_mem_breakdown", v))
        if do_slow or self._disks is None:
            self._refresh_async("disks", _disk_drives, lambda v: setattr(self, "_disks", v))
        data = {
            "date": now.strftime("%A, %B %d %Y").upper(),
            "time": now.strftime("%I:%M %p"),
            "cpu_pct": cpu,
            "mem_pct": vm.percent,
            "mem_used_gb": round(_gb(vm.total - vm.available), 2),
            "mem_total_gb": round(_gb(vm.total), 2),
            "swap_used_gb": round(_gb(swap.used), 2),
            "swap_total_gb": round(_gb(swap.total), 2),
            "mem_breakdown": self._mem_breakdown,
            "downloads": downloads.manager.snapshot(),
            "gpu_name": gpu["gpu_name"] if gpu else "",
            "disks": self._disks,
            "disk_read_mbps": read_mbps,
            "disk_write_mbps": write_mbps,
            "net_up": up_kbps,
            "net_down": down_kbps,
            "gpu_util": gpu["gpu_util"] if gpu else 0,
            "gpu_temp": gpu["gpu_temp"] if gpu else 0,
            "gpu_mem_used": gpu["gpu_mem_used"] if gpu else 0,
            "gpu_mem_total": gpu["gpu_mem_total"] if gpu else 0,
            "gpu_available": gpu is not None,
            "vram_cap_gb": config.OLLAMA_MAX_VRAM_GB,
            "jarvis_state": self._jarvis_state,
            "last_activation": self._last_activation,
            "last_backend": self._last_backend,
            "last_error": self._last_error,
            "usage": self._usage_rows(),
            "weather": self._weather_cache,
            # Every fast tick so the card's countdowns stay live.
            "reminders": self._reminder_store.dashboard_rows() if self._reminder_store else [],
            "version": version.version_string(),
            "notifications": self._notifications,
        }

        if do_slow:
            data["processes"] = self._top_processes()
            self._refresh_async("projects", self._recent_projects,
                                lambda v: setattr(self, "_projects_cache", v))
            data["projects"] = self._projects_cache
            data["subsystems"] = self._subsystems()
        else:
            data["processes"] = None
            data["projects"] = None
            data["subsystems"] = None

        # Keep last-known lists on fast ticks (avoid clobbering with None in JS).
        script = (
            "(function(d){"
            "if(d.processes===null) delete d.processes;"
            "if(d.projects===null) delete d.projects;"
            "if(d.subsystems===null) delete d.subsystems;"
            "window.__jarvisLast = Object.assign(window.__jarvisLast || {}, d);"
            "window.updateDashboard(window.__jarvisLast);"
            f"}})({json.dumps(data)});"
        )
        self._view.page().runJavaScript(script)

    def _push_voice(self) -> None:
        """Who's talking right now, and how loud the mic is (10x a second)."""
        ear = self._voice_activation
        if speech.is_speaking():
            # The mic hears JARVIS too; "both" = someone is talking over it.
            speaker = "both" if duplex.user_talking_over() else "jarvis"
        elif ear is not None and ear.voice_active:
            speaker = "user"
        else:
            speaker = "none"
        payload = {
            "speaker": speaker,
            "level": round(ear.level, 3) if ear is not None else 0.0,
            "mic": bool(ear is not None and ear.running),
            "conversation": config.ALWAYS_LISTEN,
            "barge_in": config.ALWAYS_LISTEN and config.BARGE_IN,
            "open_mic": config.OPEN_MIC,
        }
        self._view.page().runJavaScript(f"window.updateVoice && window.updateVoice({json.dumps(payload)});")

    def _installed_local_models(self) -> set[str] | None:
        """Names of models Ollama has pulled, or None if Ollama is unreachable.

        Never blocks the 1 s UI tick: returns the cache shared with
        downloads.py and refreshes it on the background pool when it's older
        than OLLAMA_TAGS_REFRESH_SEC — or was just invalidated by a finished
        download, so that model's button enables right away.
        """
        names, age = downloads.peek_installed_models()
        if age >= OLLAMA_TAGS_REFRESH_SEC:
            self._refresh_async("ollama_tags", lambda: downloads.installed_models(max_age=0),
                                lambda _names: None)  # installed_models() updates the shared cache
        return names

    def _usage_rows(self) -> list[dict]:
        cloud = [
            ("gemini", "GEMINI", bool(config.GEMINI_API_KEY)),
            ("claude", "CLAUDE", bool(config.ANTHROPIC_API_KEY)),
            ("openai", "OPENAI", bool(config.OPENAI_API_KEY)),
        ]
        if self._brain is None:
            return [
                {"name": label, "backend": backend, "available": False,
                 "clickable": False, "active": False, "note": "not initialized"}
                for backend, label, _ in cloud
            ]

        installed = self._installed_local_models()

        entries = [
            (backend, label, configured, "no API key set in .env")
            for backend, label, configured in cloud
        ]
        download_state: dict[str, dict] = {}  # backend id -> pill extras
        for model in config.LOCAL_MODELS:
            backend_id = f"ollama/{model}"
            busy = downloads.manager.active(downloads.model_task_id(model))
            if busy is not None:
                pct = busy["pct"] or 0
                configured, note = False, f"downloading — {pct:.0f}%"
                download_state[backend_id] = {"download_pct": round(pct)}
            elif installed is None:
                configured, note = False, "Ollama isn't running"
            elif downloads.canonical_model(model) in installed or model in installed:
                configured, note = True, ""
            else:
                # Clicking it downloads the model in the background, then switches.
                configured, note = True, "not downloaded yet — click to download"
                download_state[backend_id] = {"downloadable": True}
            entries.append((backend_id, f"{model.upper()} · LOCAL", configured, note))

        rows = []
        for backend_id, label, configured, offline_note in entries:
            stats = self._brain.usage.get(
                backend_id, {"requests": 0, "input_tokens": 0, "output_tokens": 0}
            )
            total = stats["input_tokens"] + stats["output_tokens"]
            row = {
                "name": label,
                "backend": backend_id,
                "clickable": configured,
                "active": self._brain.active_backend == backend_id,
                **download_state.get(backend_id, {}),
            }
            if stats["requests"] > 0:
                row.update({
                    "available": True,
                    "figure": f"{stats['requests']} req · {total:,} tok",
                    "pct": min(100, total / 200),
                })
            else:
                row.update({
                    "available": False,
                    "note": "no requests yet this session" if configured else offline_note,
                })
            rows.append(row)

        openai_org = self._openai_usage_cache
        if openai_org.get("available"):
            for row in rows:
                if row["backend"] == "openai" and row["available"]:
                    row["figure"] += f" · org today: {openai_org.get('total_tokens', 0):,} tok"

        return rows

    def _subsystems(self) -> list[dict]:
        browser_status = "STANDBY"
        if self._brain is not None and self._brain.browser_active:
            browser_status = "ONLINE"

        ear = self._voice_activation
        if ear is None or not ear.running:
            voice_status = "OFFLINE"  # no microphone
        elif ear.is_listening:
            voice_status = "ONLINE"   # waiting for a clap / the wake word
        else:
            voice_status = "BUSY"     # in a conversation
        voice_sub = "open mic" if config.OPEN_MIC else 'clap + "hey jarvis"'
        if config.ALWAYS_LISTEN:
            voice_sub += " · always listening, talk over JARVIS to interrupt"

        busy = self._jarvis_state not in ("idle", "error")
        return [
            {"title": "Speech Recognition (Vosk)", "sub": "offline STT", "status": "ONLINE"},
            {"title": "Text-to-Speech", "sub": "edge-tts / SAPI5 fallback", "status": "ONLINE"},
            {"title": "Browser Control", "sub": "Playwright / Chromium", "status": browser_status},
            {"title": "Voice Activation", "sub": voice_sub, "status": voice_status},
            {"title": "Conversation", "sub": "current turn", "status": "BUSY" if busy else "ONLINE"},
        ]

    def _top_processes(self) -> list[dict]:
        current_pids = set(psutil.pids())
        for pid in list(self._proc_cache):
            if pid not in current_pids:
                del self._proc_cache[pid]
        for pid in current_pids:
            if pid not in self._proc_cache:
                try:
                    proc = psutil.Process(pid)
                    proc.cpu_percent(None)
                    self._proc_cache[pid] = proc
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue

        rows = []
        for proc in self._proc_cache.values():
            try:
                cpu = proc.cpu_percent(None)
                mem = proc.memory_percent()
                name = proc.name()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
            rows.append((cpu, mem, name))

        rows.sort(key=lambda r: r[0], reverse=True)
        return [
            {"title": name, "sub": f"{mem:.1f}% memory", "right": f"{cpu:.0f}%"}
            for cpu, mem, name in rows[:6]
        ]

    def _recent_projects(self) -> list[dict]:
        root = config.PROJECTS_ROOT
        if not os.path.isdir(root):
            return [{"title": "(no folder found)", "sub": root}]
        try:
            entries = [e for e in os.scandir(root) if e.is_dir() and not e.name.startswith(".")]
        except OSError:
            return [{"title": "(couldn't read projects folder)"}]

        entries.sort(key=lambda e: e.stat().st_mtime, reverse=True)
        return [
            {"title": entry.name, "sub": self._git_status(entry.path)}
            for entry in entries[:3]
        ]

    def _git_status(self, path: str) -> str:
        if not os.path.isdir(os.path.join(path, ".git")):
            age = time.time() - os.path.getmtime(path)
            return f"not a git repo · modified {_format_duration(age)} ago"
        try:
            branch = subprocess.run(
                ["git", "-C", path, "branch", "--show-current"],
                capture_output=True, text=True, timeout=3,
            ).stdout.strip()
            porcelain = subprocess.run(
                ["git", "-C", path, "status", "--porcelain"],
                capture_output=True, text=True, timeout=3,
            ).stdout
            dirty = bool(porcelain.strip())
            return f"{branch or '(detached HEAD)'} · {'uncommitted changes' if dirty else 'clean'}"
        except (subprocess.SubprocessError, OSError):
            return "git status unavailable"


def _format_duration(seconds: float) -> str:
    seconds = int(seconds)
    days, seconds = divmod(seconds, 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes, _ = divmod(seconds, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    parts.append(f"{hours}h")
    parts.append(f"{minutes}m")
    return " ".join(parts)
