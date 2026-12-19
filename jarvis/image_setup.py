"""Background setup for local image generation, so JARVIS starts immediately.

First use on an NVIDIA machine needs about 10 GB: the CUDA build of PyTorch
(~3 GB), the diffusers stack, and the SDXL-Turbo weights (~7 GB). This runs as
a downloads.py task — the dashboard shows a progress bar for each stage —
while the rest of JARVIS keeps working; image requests meanwhile get a "still
downloading, N%" reply.

The weights download runs in a child process (`python -m jarvis.image_setup
weights`) so torch/diffusers never load into JARVIS just to download; its
progress is measured from the growing files in the Hugging Face cache.

JARVIS never imports torch before setup has completed (image_gen gates on
ready()), so replacing PyTorch inside the running app's venv is safe. A lock
file keeps two JARVIS windows from installing at the same time.
"""

import importlib
import importlib.metadata
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path

import psutil

from . import config, downloads

TASK_ID = "image-setup"
TORCH_INDEX_URL = "https://download.pytorch.org/whl/cu130"
IMAGE_LIBS = ("diffusers", "transformers", "accelerate")
ROOT = Path(__file__).resolve().parent.parent
REQUIREMENTS = ROOT / "requirements-image.txt"
STAMP_DIR = Path(sys.prefix) / ".jarvis-setup"   # inside the venv, like the launcher's stamps
WEIGHTS_STAMP = STAMP_DIR / "image-model"
LOCK_PATH = STAMP_DIR / "image-setup.lock"
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_PIP_PROGRESS = re.compile(r"^Progress (\d+) of (\d+)$")
_PIP_DOWNLOADING = re.compile(r"^Downloading (?P<file>\S+?\.(?:whl|tar\.gz|zip))\s*\((?P<size>[^)]*)\)")

_children: set[subprocess.Popen] = set()


# -- State ---------------------------------------------------------------------

def gpu_present() -> bool:
    return shutil.which("nvidia-smi") is not None


def _version(dist: str) -> str | None:
    try:
        return importlib.metadata.version(dist)
    except importlib.metadata.PackageNotFoundError:
        return None


def torch_ready() -> bool:
    version = _version("torch")
    return bool(version and "+cu" in version)  # PyPI's Windows wheels are CPU-only


def libs_ready() -> bool:
    return all(_version(dist) for dist in IMAGE_LIBS)


def weights_ready() -> bool:
    return WEIGHTS_STAMP.exists()


def ready() -> bool:
    return torch_ready() and libs_ready() and weights_ready()


def wanted() -> bool:
    """Whether local image generation should be set up on this machine."""
    return config.IMAGE_BACKEND in ("local", "auto") and gpu_present()


def start() -> bool:
    """Start (or resume) setup in the background. False if not needed or already running."""
    if not wanted() or ready():
        return False
    model = config.LOCAL_IMAGE_MODEL.split("/")[-1]
    return downloads.manager.start(TASK_ID, f"Image generation · {model}", "image", _run)


def busy_message() -> str | None:
    """Spoken reply for image requests while setup runs, else None."""
    info = downloads.manager.active(TASK_ID)
    if info is None:
        return None
    where = info["stage"].lower()
    if info["pct"] is not None:
        where += f", {downloads.describe(info)}"
    return f"Image generation is still being set up: {where}. I'll let you know when it's ready."


def invalidate_weights() -> None:
    """Forget a weights download whose files have since gone missing."""
    WEIGHTS_STAMP.unlink(missing_ok=True)


def shutdown() -> None:
    """On quit: stop a weights download (Hugging Face resumes it next time).
    A running pip install is left to finish — killing it midway can leave a
    half-installed PyTorch — and the lock keeps the next launch waiting for it."""
    for proc in list(_children):
        if getattr(proc, "jarvis_kind", "") == "weights" and proc.poll() is None:
            proc.kill()


# -- The setup task ------------------------------------------------------------

def _run(progress: downloads.Progress) -> None:
    _acquire_lock(progress)
    try:
        if not torch_ready():
            if _version("torch"):
                progress.stage("Removing CPU-only PyTorch")
                _pip(progress, "uninstall", "-y", "torch")
            progress.stage("Installing PyTorch (CUDA)")
            _pip(progress, "install", "torch", "--index-url", TORCH_INDEX_URL, "--progress-bar", "raw")
        if not libs_ready():
            progress.stage("Installing image libraries")
            _pip(progress, "install", "-r", str(REQUIREMENTS), "--progress-bar", "raw")
        importlib.invalidate_caches()
        if not (torch_ready() and libs_ready()):
            raise RuntimeError("the image packages are still missing after installing them")
        if not weights_ready():
            progress.stage("Downloading model weights")
            _download_weights(progress)
            STAMP_DIR.mkdir(parents=True, exist_ok=True)
            WEIGHTS_STAMP.touch()
    finally:
        _release_lock()


def _spawn(cmd: list[str], kind: str, env: dict | None = None) -> subprocess.Popen:
    proc = subprocess.Popen(
        cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", creationflags=_NO_WINDOW,
        env={**os.environ, "PYTHONUNBUFFERED": "1", **(env or {})},
    )
    proc.jarvis_kind = kind
    _children.add(proc)
    _write_lock()  # record the child so a relaunch waits for it
    return proc


def _pip(progress: downloads.Progress, *args: str) -> None:
    proc = _spawn([sys.executable, "-m", "pip", *args, "--disable-pip-version-check"], "pip")
    tail: deque[str] = deque(maxlen=20)
    for raw in proc.stdout:
        line = raw.strip()
        if not line:
            continue
        tail.append(line)
        if m := _PIP_PROGRESS.match(line):
            progress.update(float(m.group(1)), float(m.group(2)))
        elif (m := _PIP_DOWNLOADING.match(line)) and ".metadata" not in line:
            # pip prints a full URL for non-PyPI indexes (the PyTorch one)
            name, _, rest = m.group("file").rsplit("/", 1)[-1].partition("-")
            progress.note(f"Downloading {name} {rest.split('-')[0]} ({m.group('size')})")
        elif line.startswith("Installing collected packages"):
            progress.stage("Installing packages")
    proc.wait()
    _children.discard(proc)
    if proc.returncode != 0:
        errors = [ln for ln in tail if ln.startswith("ERROR")] or list(tail)[-3:]
        raise RuntimeError(("pip failed: " + " ".join(errors))[:250])


def _weights_blobs_dir() -> Path:
    return _hf_hub_cache() / ("models--" + config.LOCAL_IMAGE_MODEL.replace("/", "--")) / "blobs"


def _download_weights(progress: downloads.Progress) -> None:
    blobs = _weights_blobs_dir()
    proc = _spawn([sys.executable, "-m", "jarvis.image_setup", "weights"], "weights", env={
        "HF_HUB_DISABLE_PROGRESS_BARS": "1",
        # Xet's Rust downloader does its own networking (bypassing fix_hf_tls)
        # and stalled here with repeated timeouts; the classic HTTP path uses
        # the fixed client, writes .incomplete files sequentially (so the
        # progress bar is accurate) and resumes cleanly after a restart.
        "HF_HUB_DISABLE_XET": "1",
    })
    lines: queue.Queue[str] = queue.Queue()

    def pump() -> None:
        for raw in proc.stdout:
            lines.put(raw.strip())

    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    total, tail = 0.0, deque(maxlen=20)

    def drain() -> None:
        nonlocal total
        while True:
            try:
                line = lines.get_nowait()
            except queue.Empty:
                return
            if line:
                tail.append(line)
            if line.startswith("TOTAL "):
                total = float(line.split()[1])

    while proc.poll() is None:
        drain()
        done = _dir_bytes(blobs)  # complete + .incomplete blobs, so it grows live
        progress.update(min(done, total) if total else done, total)
        time.sleep(1.0)
    reader.join(timeout=5)
    drain()
    _children.discard(proc)
    if proc.returncode != 0:
        errors = [ln for ln in tail if ln.startswith("ERROR")] or list(tail)[-2:]
        raise RuntimeError(("weights download failed: " + " ".join(errors))[:250])


def _hf_hub_cache() -> Path:
    """Same resolution as huggingface_hub.constants.HF_HUB_CACHE, without importing it."""
    explicit = os.getenv("HF_HUB_CACHE") or os.getenv("HUGGINGFACE_HUB_CACHE")
    if explicit:
        return Path(os.path.expandvars(os.path.expanduser(explicit)))
    home = os.getenv("HF_HOME") or os.path.join(
        os.getenv("XDG_CACHE_HOME", os.path.join(os.path.expanduser("~"), ".cache")), "huggingface")
    return Path(os.path.expandvars(os.path.expanduser(home))) / "hub"


def _dir_bytes(path: Path) -> float:
    # os.stat per file, not DirEntry.stat(): on Windows the directory listing
    # reports a stale size for files another process is still writing, which
    # froze the progress bar at the size the download had when it started.
    total = 0.0
    try:
        entries = list(os.scandir(path))
    except OSError:
        return 0.0
    for entry in entries:
        try:
            total += os.stat(entry.path).st_size
        except OSError:
            continue  # renamed from .incomplete mid-scan
    return total


# -- Cross-window lock ---------------------------------------------------------

def _lock_holders_alive() -> bool:
    try:
        pids = json.loads(LOCK_PATH.read_text()).get("pids", [])
    except (OSError, ValueError):
        return False
    for pid in pids:
        if pid == os.getpid():
            continue
        try:
            if psutil.Process(pid).name().lower().startswith("python"):
                return True
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return False


def _acquire_lock(progress: downloads.Progress) -> None:
    STAMP_DIR.mkdir(parents=True, exist_ok=True)
    waiting = False
    while True:
        try:
            os.close(os.open(LOCK_PATH, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            _write_lock()
            return
        except FileExistsError:
            if not _lock_holders_alive():
                LOCK_PATH.unlink(missing_ok=True)  # stale: its holders have exited
                continue
            if not waiting:
                progress.stage("Another JARVIS window is setting this up — waiting for it")
                waiting = True
            if torch_ready() and libs_ready():
                # It's on the weights: show its download growing (total unknown here).
                progress.update(_dir_bytes(_weights_blobs_dir()))
            time.sleep(2)


def _write_lock() -> None:
    pids = [os.getpid()] + [p.pid for p in _children if p.poll() is None]
    try:
        LOCK_PATH.write_text(json.dumps({"pids": pids}))
    except OSError:
        pass


def _release_lock() -> None:
    if any(p.poll() is None for p in _children):
        _write_lock()  # a child outlives us (quit mid-install): keep it locked
    else:
        LOCK_PATH.unlink(missing_ok=True)


# -- Hugging Face TLS + the weights child process ----------------------------------

_hf_tls_fixed = False


def fix_hf_tls() -> None:
    """Give huggingface_hub a plain stdlib TLS context.

    Its HTTP client otherwise builds a truststore SSLContext, which recurses
    infinitely on Python 3.14 (RecursionError on every download). The stdlib
    context on Windows still loads the system certificate stores, so HTTPS
    scanning by antivirus (the reason pip-system-certs is installed) keeps
    working."""
    global _hf_tls_fixed
    if _hf_tls_fixed:
        return
    import ssl

    import httpx2
    from huggingface_hub import set_client_factory
    from huggingface_hub.utils._http import hf_request_event_hook

    ctx = ssl.create_default_context()
    set_client_factory(lambda: httpx2.Client(
        verify=ctx, event_hooks={"request": [hf_request_event_hook]},
        follow_redirects=True, timeout=None,
    ))
    _hf_tls_fixed = True


def _repo_bytes(repo_id: str, kwargs: dict) -> int:
    """Total size of the files a snapshot_download call will fetch."""
    from huggingface_hub import HfApi
    from huggingface_hub.utils import filter_repo_objects

    info = HfApi().model_info(repo_id, revision=kwargs.get("revision"), files_metadata=True)
    sizes = {s.rfilename: (s.size or 0) for s in (info.siblings or [])}
    wanted_files = filter_repo_objects(
        list(sizes), allow_patterns=kwargs.get("allow_patterns"),
        ignore_patterns=kwargs.get("ignore_patterns"))
    return sum(sizes[f] for f in wanted_files)


def _child_download_weights() -> None:
    fix_hf_tls()
    import diffusers.pipelines.pipeline_utils as pipeline_utils
    from diffusers import DiffusionPipeline
    from huggingface_hub import hf_hub_download

    # diffusers decides which files the fp16 variant needs, then calls
    # snapshot_download — report the total size of exactly that set first.
    real_snapshot_download = pipeline_utils.snapshot_download

    def reporting_snapshot_download(repo_id, *args, **kwargs):
        try:
            print(f"TOTAL {_repo_bytes(repo_id, kwargs)}", flush=True)
        except Exception as exc:  # noqa: BLE001 — progress just stays indeterminate
            print(f"NOTE total size unknown: {exc}", flush=True)
        return real_snapshot_download(repo_id, *args, **kwargs)

    pipeline_utils.snapshot_download = reporting_snapshot_download
    DiffusionPipeline.download(config.LOCAL_IMAGE_MODEL, variant="fp16")
    hf_hub_download(config.LOCAL_IMAGE_MODEL, "model_index.json", local_files_only=True)  # verify
    print("DONE", flush=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["weights"]:
        try:
            _child_download_weights()
        except Exception as exc:  # noqa: BLE001
            print(f"ERROR {type(exc).__name__}: {exc}", flush=True)
            sys.exit(1)
