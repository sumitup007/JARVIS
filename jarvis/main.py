"""Entry point: floating JARVIS icon, click / clap-twice / "hey jarvis" to talk.

The microphone stays open the whole time (voice_activation.py): a
conversation keeps going until you stop talking, and you can talk over JARVIS
(conversation_worker.py, duplex.py)."""

import os
import subprocess
import sys
import time

from PyQt6.QtCore import QObject, QTimer, pyqtSignal
from PyQt6.QtWidgets import QApplication

from . import coder, config, downloads, image_setup, screen_agent, self_edit, speech
from .brain import Brain, local_backend_id
from .conversation_worker import (WAKE_WORD_GREETINGS, AnnounceWorker, ConversationWorker,
                                  ModelLoadWorker, TextCommandWorker)
from .dashboard import SystemDashboard
from .desktop_services import MainThreadServices
from .hotkeys import GlobalHotkeyFilter
from .ink_overlay import InkOverlay
from .overlay import JarvisOverlay
from .reminders import ReminderStore
from .tray import JarvisTray
from .voice_activation import VoiceActivationListener

# Error toasts are throttled so a flapping backend can't spam balloons.
ERROR_TOAST_MIN_INTERVAL_SEC = 30.0

DEFAULT_TOOLTIP = 'JARVIS — click to talk, double-clap or "hey jarvis" also works'

# Not a person waking JARVIS up: what the open mic happened to hear.
OPEN_MIC_ACTIVATION = "open_mic"

# Activation sources allowed to wake JARVIS from sleep mode.
WAKE_CAPABLE_ACTIVATIONS = ("wake_word", "hotkey")

# Exit code that tells scripts/launch.ps1 to start JARVIS again (after a code
# change). Not 3: that's what a crash (abort) exits with on Windows.
RESTART_EXIT_CODE = 75
# Running this long after starting counts as "the new code works": a code
# change that crashes JARVIS before then is undone by the launcher.
BOOT_CONFIRM_MS = 20000


class _AppSignals(QObject):
    """Cross-thread requests into JarvisApp (which isn't a QObject itself).

    Brain tools run on worker threads; emitting these signals delivers the
    call queued onto the main thread where JarvisApp's state lives.
    """

    sleep_requested = pyqtSignal()
    download_finished = pyqtSignal(dict)  # downloads.py task info, from its worker thread
    agent_event = pyqtSignal(str, dict)   # screen_agent events, from the agent's thread
    coder_event = pyqtSignal(str, dict)   # coder events (changes to JARVIS's own code), any thread

AGENT_BANNERS = {
    "drive": "JARVIS is controlling the screen  ·  Esc Esc or say \"stop\"",
    "background": "JARVIS is working in the background  ·  say \"stop\"",
    "guide": "JARVIS guide  ·  follow the pointer  ·  say \"stop\" when you're done",
    "dry-run": "JARVIS is planning (dry run)",
}


class JarvisApp:
    def __init__(self) -> None:
        self.app = QApplication(sys.argv)
        # Closing the dashboard (or any incidental window) must not kill JARVIS —
        # only the explicit "Quit JARVIS" menu action should.
        self.app.setQuitOnLastWindowClosed(False)

        self.overlay = JarvisOverlay()
        self.voice_activation = VoiceActivationListener()
        self.dashboard = SystemDashboard()
        self.tray = JarvisTray()  # system-tray presence + toast notifications
        self.reminder_store = ReminderStore()  # main thread: owns the QTimer scheduling
        self.desktop_services = MainThreadServices()  # main thread: screenshots + clipboard
        self._signals = _AppSignals()
        self._signals.sleep_requested.connect(self._enter_sleep)  # queued from worker threads
        self.brain = Brain(
            show_dashboard_callback=self.dashboard.request_open,
            reminder_store=self.reminder_store,
            desktop_services=self.desktop_services,
            sleep_callback=self._signals.sleep_requested.emit,
        )
        self.dashboard.attach(
            brain=self.brain,
            voice_activation=self.voice_activation,
            reminder_store=self.reminder_store,
        )
        self.dashboard.bridge.command_handler = self._handle_dashboard_command
        self.dashboard.bridge.backend_handler = self._handle_backend_switch
        self.worker: ConversationWorker | None = None
        self.text_worker: TextCommandWorker | None = None
        self.announce_worker: AnnounceWorker | None = None
        self._announcement_queue: list[tuple[str, str]] = []  # (text, source)
        # Model warm-ups in flight; references kept so the QThreads aren't
        # garbage-collected while running.
        self._load_workers: set[ModelLoadWorker] = set()
        self._jarvis_state = "idle"
        self._dashboard_visible = False
        self._asleep = False  # sleep/privacy mode: only wake word or hotkey activates
        self._last_error_toast = 0.0  # throttles error toasts (see _maybe_error_toast)

        # Global hotkeys: Ctrl+Alt+J = talk, Ctrl+Alt+D = dashboard. Registered
        # here (the QApplication exists), unregistered on quit; a failed
        # registration only prints a warning inside register().
        self.hotkeys = GlobalHotkeyFilter()
        self.app.installNativeEventFilter(self.hotkeys)
        self.hotkeys.register()
        self.hotkeys.hotkey_talk.connect(lambda: self.start_turn("hotkey"))
        self.hotkeys.hotkey_dashboard.connect(self.dashboard.request_open)
        self.app.aboutToQuit.connect(self.hotkeys.unregister)

        # Tray menu/icon drive the same code paths as the orb/hotkeys.
        self.tray.talk_requested.connect(lambda: self.start_turn("tray"))
        self.tray.dashboard_requested.connect(self.dashboard.request_open)
        self.tray.sleep_toggled.connect(self._on_tray_sleep_toggled)
        self.tray.quit_requested.connect(self.app.quit)

        self.overlay.activated.connect(self.start_turn)
        self.overlay.quit_requested.connect(self.app.quit)
        self.overlay.dashboard_requested.connect(self.dashboard.request_open)
        self.voice_activation.activation_requested.connect(self.start_turn)
        self.voice_activation.utterance_heard.connect(self._on_open_mic_utterance)
        self.voice_activation.error.connect(self._on_activation_error)
        self.reminder_store.announce.connect(self._on_reminder_announce)
        self.dashboard.visibility_changed.connect(self._on_dashboard_visibility_changed)
        self.app.aboutToQuit.connect(self.brain.close)
        self.app.aboutToQuit.connect(self.dashboard.shutdown)

        # Background downloads (models, image runtime): JARVIS stays usable
        # while they run; completions are delivered onto the main thread.
        self._switch_after_download: set[str] = set()  # models to switch to once pulled
        self._signals.download_finished.connect(self._on_download_finished)
        downloads.manager.add_listener(self._signals.download_finished.emit)
        self._download_status_timer = QTimer()
        self._download_status_timer.timeout.connect(self._refresh_download_status)
        self._download_status_timer.start(2000)
        self.app.aboutToQuit.connect(image_setup.shutdown)

        # Screen agent ("take over and ..."): runs on its own thread; its
        # events are spoken, toasted, and drawn by the click-through ink layer.
        self.ink = InkOverlay()
        self._agent_activity = ""  # tray tooltip line while a screen task runs
        self._listen_after_announcement = False  # agent asked a yes/no question
        self._signals.agent_event.connect(self._on_agent_event)
        screen_agent.agent.add_listener(self._signals.agent_event.emit)
        screen_agent.agent.capture_hooks = (self.ink.hide_for_capture, self.ink.restore_after_capture)
        self.app.aboutToQuit.connect(lambda: screen_agent.agent.stop("JARVIS is closing"))

        # Self-editing ("change your code so that ..."): Claude Code edits the
        # source in the background; a finished change loads on restart.
        self._coder_activity = ""
        self._restart_timer: QTimer | None = None
        self._signals.coder_event.connect(self._on_coder_event)
        coder.agent.add_listener(self._signals.coder_event.emit)
        self.app.aboutToQuit.connect(coder.agent.shutdown)

    def _is_busy(self) -> bool:
        return (
            (self.worker is not None and self.worker.isRunning())
            or (self.text_worker is not None and self.text_worker.isRunning())
            or (self.announce_worker is not None and self.announce_worker.isRunning())
        )

    def start_turn(self, *args) -> None:
        """Start a conversation. args: (activation method, request already heard)."""
        if self._is_busy():
            return

        activation_method = args[0] if args and isinstance(args[0], str) else "click"
        first_text = args[1] if len(args) > 1 else None
        wake_audio = self.voice_activation.take_wake_audio() if activation_method == "wake_word" else None
        if self._asleep:
            if activation_method not in WAKE_CAPABLE_ACTIVATIONS:
                return  # asleep: claps, orb clicks and the open mic are ignored
            self._wake_up()
        self.dashboard.set_last_activation(activation_method)

        self.voice_activation.suspend()

        self.worker = ConversationWorker(
            self.brain, activation_method, ear=self.voice_activation, first_text=first_text,
            wake_audio=wake_audio, keep_going=lambda: not self._asleep)
        self.worker.state_changed.connect(self._on_state_changed)
        self.worker.partial_transcript.connect(self.dashboard.set_live_transcript)
        self.worker.transcript_ready.connect(self._on_voice_transcript)
        self.worker.reply_ready.connect(self._on_reply_ready)
        self.worker.error.connect(self._on_turn_error)
        self.worker.finished_turn.connect(self._on_turn_finished)
        self.worker.start()

    def _on_turn_finished(self) -> None:
        # A sweep-tick announcement can start in the gap between the worker
        # thread ending and this queued slot running — if it owns the mic now,
        # leave resume/drain to _on_announcement_finished.
        if self.announce_worker is not None and self.announce_worker.isRunning():
            return
        # Announcements that came due mid-conversation were queued — speak the
        # backlog now (keeps voice activation suspended); otherwise release the mic.
        if self._announcement_queue:
            self._speak_announcement(*self._announcement_queue.pop(0))
        else:
            self.voice_activation.resume()

    def _start_turn_or_resume(self, *args) -> None:
        """start_turn() after an announcement; if it can't start (asleep, or a
        typed command is running), turn wake-word detection back on rather
        than leave it off."""
        self.start_turn(*args)
        talking = any(w is not None and w.isRunning() for w in (self.worker, self.announce_worker))
        if not talking:
            self.voice_activation.resume()

    def _on_open_mic_utterance(self, text: str) -> None:
        """config.OPEN_MIC: something was said with no wake word — answer it."""
        if not self._is_busy() and not self._asleep:
            print(f"[Open mic] {text}")
            self.start_turn(OPEN_MIC_ACTIVATION, text)

    # -- Reminder announcements (fired by ReminderStore on the main thread) ----

    def _on_reminder_announce(self, text: str) -> None:
        print(f"[Reminder] {text}")
        self.dashboard.add_notification(text, kind="reminder")
        # Reminders toast even while asleep — sleep silences chatter, not alarms.
        if config.TOASTS_ENABLED:
            self.tray.notify("Reminder", text, kind="reminder")
        self._announce(text)

    def _announce(self, text: str, source: str = "") -> None:
        """Say `text` unprompted. `source` "agent" marks the screen agent's
        lines, so "stop" said over one of them stops the agent too."""
        if self._is_busy():
            # A turn (or another announcement) owns the mic/speakers — queue it.
            self._announcement_queue.append((text, source))
            return
        self._speak_announcement(text, source)

    # -- Model loading ("I am ready for you, SUMITUP") ---------------------------

    def _load_model(self, backend: str) -> None:
        """Load `backend`'s model in the background, then announce readiness."""
        if backend.startswith("ollama/"):
            if self._download_if_missing(backend):
                return  # loads (and announces) once the download finishes
            self.dashboard.bridge.reply_ready.emit(f"Loading {backend.upper()}…")
        worker = ModelLoadWorker(self.brain, backend)
        worker.loaded.connect(self._on_model_loaded)
        worker.failed.connect(self._on_model_load_failed)
        worker.finished.connect(lambda w=worker: self._load_workers.discard(w))
        self._load_workers.add(worker)
        worker.start()

    def _on_model_loaded(self, backend: str) -> None:
        if backend != self.brain.active_backend:
            return  # switched again while this one loaded — only the latest speaks
        print(f"[JARVIS] Model ready: {backend}")
        self.dashboard.bridge.reply_ready.emit(f"{backend.upper()} is loaded. {config.READY_PHRASE}.")
        if not self._asleep:  # sleep mode silences chatter
            self._announce(config.READY_PHRASE)

    def _on_model_load_failed(self, backend: str, message: str) -> None:
        if backend != self.brain.active_backend:
            return
        self._on_dashboard_error(f"Couldn't load {backend}: {message}")

    # -- Background downloads ----------------------------------------------------

    def _download_if_missing(self, backend: str) -> bool:
        """If a local backend's model isn't pulled yet, download it in the
        background and switch to it when done. True if a download is running."""
        model = downloads.canonical_model(backend.split("/", 1)[1])
        if downloads.manager.active(downloads.model_task_id(model)) is None:
            installed = downloads.installed_models(max_age=5)
            if installed is None or model in installed:
                return False  # already there (or Ollama is down — loading will say so)
            downloads.pull_model(model)
        self._switch_after_download.add(model)
        self.dashboard.bridge.reply_ready.emit(
            f"Downloading {model} in the background — progress is at the top of the "
            "dashboard. I'll switch to it and let you know when it's ready.")
        return True

    def _register_local_model(self, model: str) -> str:
        """Make a freshly pulled model a selectable brain; returns its backend id."""
        for existing in config.LOCAL_MODELS:
            if downloads.canonical_model(existing) == model:
                backend = local_backend_id(existing)
                break
        else:
            config.LOCAL_MODELS.append(model)
            backend = local_backend_id(model)
        self.brain.usage.setdefault(backend, {"requests": 0, "input_tokens": 0, "output_tokens": 0})
        return backend

    def _on_download_finished(self, info: dict) -> None:
        if info["status"] != "done":
            self._switch_after_download.discard(info["label"])
            message = f"Download failed: {info['label']} — {info['error']}"
            self.dashboard.add_notification(
                message[:80], body=message + "\n\nUse Retry in the dashboard's download panel.",
                kind="error")
            if config.TOASTS_ENABLED:
                self.tray.notify("Download failed", message, kind="error")
            return

        if info["kind"] == "model":
            model = info["label"]
            downloads.invalidate_installed()
            backend = self._register_local_model(model)
            self.dashboard.add_notification(f"Downloaded {model}",
                                            body=f"{model} is ready to use as a brain.", kind="info")
            if config.TOASTS_ENABLED:
                self.tray.notify("Download complete", f"{model} is ready.", kind="info")
            if model in self._switch_after_download:
                self._switch_after_download.discard(model)
                self.brain.set_active_backend(backend)
                self._load_model(backend)  # says the ready phrase once loaded
            elif not self._asleep:
                self._announce(f"{model.replace(':', ' ')} has finished downloading.")
        elif info["kind"] == "image":
            self.dashboard.add_notification(
                "Image generation is ready",
                body="Local text-to-image is installed — try \"draw a fox in the snow\".", kind="info")
            if config.TOASTS_ENABLED:
                self.tray.notify("Download complete", "Image generation is ready.", kind="info")
            if not self._asleep:
                self._announce("Image generation is ready.")

    def _refresh_download_status(self) -> None:
        running = [t for t in downloads.manager.snapshot() if t["status"] == "running"]
        parts = [a for a in (self._agent_activity, self._coder_activity) if a]
        parts += [f"downloading {t['label']}" + (f" {t['pct']:.0f}%" if t["pct"] is not None else "")
                  for t in running]
        self.tray.set_activity("; ".join(parts))

    def _speak_announcement(self, text: str, source: str = "") -> None:
        # speech.speak blocks, so it must run off the main thread.
        self.voice_activation.suspend()
        self.announce_worker = AnnounceWorker(text, ear=self.voice_activation, source=source)
        self.announce_worker.state_changed.connect(self._on_state_changed)
        self.announce_worker.error.connect(lambda msg: print(f"[Reminder] {msg}"))
        self.announce_worker.finished.connect(self._on_announcement_finished)
        self.announce_worker.start()

    def _on_announcement_finished(self) -> None:
        worker = self.announce_worker
        interruption = worker.interruption if worker is not None else None
        if interruption is not None:
            # The user talked over the announcement.
            kind, text = interruption
            if kind == "stop":
                if worker.source == "agent" and screen_agent.agent.running:
                    screen_agent.agent.stop("you told me to stop")  # "say stop to stop me"
            else:
                # They want to say something: listen (or answer what they said).
                self._listen_after_announcement = False
                QTimer.singleShot(200, lambda: self._start_turn_or_resume("barge_in", text or None))
                return
        if self._announcement_queue:
            self._speak_announcement(*self._announcement_queue.pop(0))
        elif self._listen_after_announcement and (screen_agent.agent.pending_question
                                                  or coder.agent.awaiting_answer):
            # The screen agent asked "should I send it?" (or the coder "shall
            # I restart?") — listen for the answer without needing the wake
            # word. (A moment's delay lets the announce thread fully finish,
            # or start_turn would see it busy.)
            self._listen_after_announcement = False
            QTimer.singleShot(200, lambda: self._start_turn_or_resume("agent_question"))
        else:
            self.voice_activation.resume()

    # -- Screen agent --------------------------------------------------------

    def _on_agent_event(self, kind: str, payload: dict) -> None:
        """Main thread: an event from screen_agent's worker thread."""
        text = payload.get("text", "")
        if kind == "ink":
            self.ink.draw_requested.emit(payload.get("shapes", []))
        elif kind == "started":
            mode = payload.get("mode", "drive")
            self.ink.banner_requested.emit(AGENT_BANNERS.get(mode, ""))
            self._agent_activity = f"Screen agent: {payload.get('task', '')[:60]}"
            self._refresh_download_status()
            # The dashboard would hide the app the agent needs to see and use.
            if self._dashboard_visible:
                self.dashboard.showMinimized()
        elif kind == "step":
            self._agent_activity = f"Screen agent: step {payload.get('step')}"
            self._refresh_download_status()
        elif kind == "paused":
            self.ink.banner_requested.emit("Paused while you use the PC  ·  JARVIS carries on when you stop")
        elif kind == "resumed":
            self.ink.banner_requested.emit(AGENT_BANNERS.get(payload.get("mode", "drive"), ""))
        elif kind == "say":
            self._announce(text, source="agent")
        elif kind == "ask":
            self.dashboard.bridge.reply_ready.emit(text)
            if config.TOASTS_ENABLED:
                self.tray.notify("JARVIS needs your OK", text, kind="info")
            self._listen_after_announcement = True
            self._announce(text, source="agent")
        elif kind in ("done", "failed", "stopped"):
            self.ink.banner_requested.emit("")
            self._agent_activity = ""
            self._refresh_download_status()
            self.dashboard.add_notification(text[:80], body=text,
                                            kind="error" if kind == "failed" else "info")
            self.dashboard.bridge.reply_ready.emit(text)
            self._announce(text)

    # -- Changes to JARVIS's own code ------------------------------------------

    def _on_coder_event(self, kind: str, payload: dict) -> None:
        """Main thread: an event from coder.py (a code change in progress or done)."""
        text = payload.get("text", "")
        if kind == "started":
            self._coder_activity = f"Changing my code: {payload.get('request', '')[:50]}"
            self._refresh_download_status()
        elif kind == "activity":
            self._coder_activity = f"Changing my code: {text}"
            self._refresh_download_status()
        elif kind == "restart":
            self._request_restart()
        elif kind == "show":
            self.dashboard.show_text(payload.get("title", "Code change"), payload.get("details", ""))
        elif kind in ("ask", "done", "failed", "stopped"):
            self._coder_activity = ""
            self._refresh_download_status()
            self.dashboard.add_notification(payload.get("title") or text[:80],
                                            body=payload.get("details") or text,
                                            kind="error" if kind == "failed" else "info")
            if payload.get("quiet"):
                return  # e.g. cancelled: the reply to "cancel" already said so
            self.dashboard.bridge.reply_ready.emit(text)
            if config.TOASTS_ENABLED:
                self.tray.notify("JARVIS code change", text[:200], kind="error" if kind == "failed" else "info")
            if payload.get("listen"):
                self._listen_after_announcement = True  # "Shall I restart now?"
            self._announce(text)

    def _request_restart(self) -> None:
        """Restart to load new code, once nothing is being said or heard (the
        "Restarting now" reply is usually still being spoken)."""
        if self._restart_timer is not None:
            return
        self._restart_timer = QTimer()
        self._restart_timer.timeout.connect(self._restart_when_idle)
        self._restart_timer.start(300)

    def _restart_when_idle(self) -> None:
        if self._is_busy() or self._announcement_queue or coder.agent.running:
            return
        self._restart_timer.stop()
        print("[JARVIS] Restarting to load the new code...")
        if os.environ.get("JARVIS_LAUNCHER"):
            # scripts/launch.ps1 starts JARVIS again (installing any new
            # requirements first, and undoing the change if it crashes).
            self_edit.request_restart()
            self.app.exit(RESTART_EXIT_CODE)
            return
        # Started some other way: start the new JARVIS ourselves; it waits
        # for this one to exit before taking the mic and hotkeys.
        self_edit.mark_launching()
        subprocess.Popen([sys.executable, "-m", "jarvis.main"], cwd=self_edit.ROOT,
                         env=dict(os.environ, JARVIS_WAIT_FOR_PID=str(os.getpid())),
                         creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
        self.app.quit()

    def _show_startup_notices(self) -> None:
        """Things the last run (or the launcher) left to tell the user, e.g. a
        code change that was undone because JARVIS crashed with it."""
        for notice in self_edit.startup():
            print(f"[JARVIS] {notice}")
            self.dashboard.add_notification(notice[:80], body=notice, kind="error")
            self._announce(notice)

    # -- Sleep / privacy mode ----------------------------------------------

    def _on_tray_sleep_toggled(self, checked: bool) -> None:
        """Tray 'Sleep' menu toggled — drive the same sleep/wake paths."""
        if checked and not self._asleep:
            self._enter_sleep()
        elif not checked and self._asleep:
            self._wake_up()

    def _enter_sleep(self) -> None:
        """Main thread (queued from the go_to_sleep brain tool on a worker)."""
        self._asleep = True
        self.dashboard.set_jarvis_state("sleeping")
        self.tray.set_sleep_checked(True)
        self.tray.set_state("sleeping")
        print("[JARVIS] Sleep mode on — say \"hey jarvis\" or press Ctrl+Alt+J to wake me.")

    def _wake_up(self) -> None:
        self._asleep = False
        self.dashboard.set_jarvis_state("idle")
        self.tray.set_sleep_checked(False)
        self.tray.set_state("idle")
        print("[JARVIS] Awake.")

    def _on_state_changed(self, state: str) -> None:
        self._jarvis_state = state
        self.overlay.set_state(state)
        # While asleep, idle shows as "sleeping" on the dashboard/tray (the turn
        # that spoke "Going to sleep..." ends with an idle transition — don't let
        # it clobber the sleeping status).
        display_state = "sleeping" if (self._asleep and state == "idle") else state
        self.dashboard.set_jarvis_state(display_state)
        self.tray.set_state(display_state)
        self._update_overlay_visibility()

    def _on_dashboard_visibility_changed(self, visible: bool) -> None:
        self._dashboard_visible = visible
        self._update_overlay_visibility()

    def _update_overlay_visibility(self) -> None:
        should_show = self._jarvis_state != "idle" and not self._dashboard_visible
        if should_show:
            self.overlay.show()
        else:
            self.overlay.hide()

    def _on_voice_transcript(self, text: str) -> None:
        print(f"You said: {text}")
        self.dashboard.push_transcript(text)

    def _on_reply_ready(self, reply: str) -> None:
        print(f"JARVIS: {reply}")
        self.overlay.setToolTip(DEFAULT_TOOLTIP)
        self.dashboard.set_last_backend(self.brain.last_backend or "—")
        self.dashboard.set_last_error(None)
        self.dashboard.bridge.reply_ready.emit(reply)

    def _maybe_error_toast(self, message: str) -> None:
        """Toast a backend/tool error, throttled and suppressed while asleep."""
        if not config.TOASTS_ENABLED or self._asleep:
            return
        now = time.time()
        if now - self._last_error_toast < ERROR_TOAST_MIN_INTERVAL_SEC:
            return
        self._last_error_toast = now
        self.tray.notify("JARVIS error", message[:200], kind="error")

    def _on_turn_error(self, message: str) -> None:
        print(f"[JARVIS error] {message}")
        self._on_state_changed("error")
        self.overlay.setToolTip(message)
        self.dashboard.set_last_error(message)
        self.dashboard.add_notification(message[:80], body=message, kind="error")
        self._maybe_error_toast(message)
        self.dashboard.bridge.reply_ready.emit(f"⚠ {message}")

    def _on_activation_error(self, message: str) -> None:
        print(f"[Voice activation] {message}")

    def _handle_dashboard_command(self, text: str) -> None:
        if self._is_busy():
            self.dashboard.bridge.reply_ready.emit("JARVIS is busy right now — try again in a moment.")
            return

        self.text_worker = TextCommandWorker(self.brain, text)
        self.text_worker.reply_ready.connect(self._on_dashboard_reply)
        self.text_worker.error.connect(self._on_dashboard_error)
        # Reminders that fire mid-command get queued (_is_busy is True) — drain
        # the backlog when the command finishes, or they'd wait indefinitely.
        self.text_worker.finished.connect(self._on_text_command_finished)
        self.text_worker.start()

    def _on_text_command_finished(self) -> None:
        announcing = self.announce_worker is not None and self.announce_worker.isRunning()
        if self._announcement_queue and not announcing:
            self._speak_announcement(*self._announcement_queue.pop(0))

    def _on_dashboard_reply(self, reply: str) -> None:
        self.dashboard.bridge.reply_ready.emit(reply)
        self.dashboard.set_last_backend(self.brain.last_backend or "—")
        self.dashboard.set_last_error(None)
        self._on_state_changed("idle")
        if config.SPEAK_TYPED_REPLIES:
            # The text worker is still finishing, so this queues and is spoken
            # by _on_text_command_finished (voice activation suspended meanwhile).
            self._announce(reply)

    def _on_dashboard_error(self, message: str) -> None:
        print(f"[JARVIS error] {message}")
        self._on_state_changed("error")
        self.overlay.setToolTip(message)
        self.dashboard.set_last_error(message)
        self.dashboard.add_notification(message[:80], body=message, kind="error")
        self._maybe_error_toast(message)
        self.dashboard.bridge.reply_ready.emit(f"⚠ {message}")

    def _handle_backend_switch(self, name: str) -> None:
        try:
            backend = Brain._resolve_backend(name)
        except ValueError as exc:
            self.dashboard.bridge.reply_ready.emit(str(exc))
            return
        # A model that isn't pulled yet: download it first, switch when ready.
        if backend.startswith("ollama/") and self._download_if_missing(backend):
            return
        self.brain.set_active_backend(backend)
        print(f"[JARVIS] Switched active brain to: {backend}")
        self._load_model(backend)

    def run(self) -> int:
        self._update_overlay_visibility()  # hidden at startup: idle + dashboard about to open
        self.dashboard.request_open()
        # Pre-synthesize the most frequent lines so they play instantly.
        speech.prewarm([*WAKE_WORD_GREETINGS, config.READY_PHRASE, "Image generation is ready."])
        self.voice_activation.start()
        self._show_startup_notices()
        QTimer.singleShot(BOOT_CONFIRM_MS, self_edit.confirm_boot)  # a new code change survived startup
        self._load_model(self.brain.active_backend)  # warm the default brain, then announce
        if image_setup.start():  # first run on a GPU machine: ~10 GB, in the background
            print("[JARVIS] Setting up local image generation in the background "
                  "(progress on the dashboard).")
        print('JARVIS is running. Clap twice or say "hey jarvis" to talk (the orb only '
              "appears while it's listening/thinking/speaking, and stays hidden while the "
              "dashboard is open).")
        if config.ALWAYS_LISTEN:
            print("Always listening: after a reply just keep talking (no wake word), talk "
                  'over JARVIS to interrupt, and say "that\'s all" when you\'re done.'
                  + (" Open mic is ON: anything you say starts a conversation." if config.OPEN_MIC else ""))
        return self.app.exec()


def main() -> None:
    previous = os.environ.pop("JARVIS_WAIT_FOR_PID", "")
    if previous.isdigit():
        # Restarted by the JARVIS before us: let it release the mic and hotkeys.
        self_edit.wait_for_exit(int(previous))
    sys.exit(JarvisApp().run())


if __name__ == "__main__":
    main()
