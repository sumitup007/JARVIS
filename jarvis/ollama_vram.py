"""Cap how much GPU memory a local Ollama model may use.

Ollama has no "max VRAM in GB" setting; what it exposes is `num_gpu`, the
number of model layers offloaded to the GPU (the rest run from system RAM on
the CPU). So each model is calibrated once:

1. Load it normally. If its VRAM footprint is already within the cap, no
   option is needed.
2. Otherwise estimate the per-layer size from Ollama's own numbers, pick a
   layer count that should fit, reload, and measure — stepping down until
   the measured VRAM (weights + KV cache + compute buffers) is within the cap.

Results are saved to jarvis_data so calibration happens once per model/cap,
not on every launch. Every request for that model must then carry the same
`num_gpu`, or Ollama reloads it with a different split.
"""

import json
import math
import threading

import httpx

from . import config

_GB = 1024**3
_CACHE_PATH = config.VRAM_CALIBRATION_PATH
_lock = threading.Lock()
_cache: dict[str, dict] | None = None
# Models whose calibration failed this session: run uncapped instead of
# retrying (and failing) on every request. Not saved, so the next launch retries.
_failed: set[str] = set()


def _same_model(a: str | None, b: str) -> bool:
    """Ollama reports "llama3.2:latest" for a model configured as "llama3.2"."""
    def norm(name: str) -> str:
        return name if ":" in name else f"{name}:latest"
    return bool(a) and norm(a) == norm(b)


def options_for(model: str) -> dict:
    """Ollama `options` that keep `model` within the VRAM cap ({} if none needed).
    Blocking on first use per model (calibration loads the model) — call off
    the UI thread."""
    limit_gb = config.OLLAMA_MAX_VRAM_GB
    if limit_gb <= 0:
        return {}
    key = f"{model}@{limit_gb:g}GB"
    with _lock:
        if key in _failed:
            return {}
        cache = _load_cache()
        if key not in cache:
            try:
                cache[key] = _calibrate(model, limit_gb * _GB)
            except Exception as exc:  # noqa: BLE001 — a failed calibration must not break chat
                print(f"[VRAM] {model}: calibration failed ({exc}); running without a VRAM cap")
                _failed.add(key)
                return {}
            _save_cache(cache)
        return dict(cache[key])


def _calibrate(model: str, limit: float) -> dict:
    vram, size = _load_and_measure(model, {})
    if vram <= limit:
        print(f"[VRAM] {model}: {vram / _GB:.1f} GB fits within the cap — no limit needed")
        return {}

    layers = _layer_count(model)
    per_layer = size / layers
    num_gpu = max(0, min(layers, int(limit / per_layer)))
    for _ in range(6):
        vram, _ = _load_and_measure(model, {"num_gpu": num_gpu})
        print(f"[VRAM] {model}: num_gpu={num_gpu} -> {vram / _GB:.2f} GB on GPU")
        if vram <= limit or num_gpu == 0:
            break
        num_gpu = max(0, num_gpu - max(1, math.ceil((vram - limit) / per_layer)))
    return {"num_gpu": num_gpu}


def _load_and_measure(model: str, options: dict) -> tuple[float, float]:
    """Load `model` with `options`; return (bytes in VRAM, total bytes loaded)."""
    httpx.post(
        f"{config.OLLAMA_HOST}/api/generate",
        json={"model": model, "prompt": "", "options": options},
        timeout=config.OLLAMA_TIMEOUT_SEC,
    ).raise_for_status()
    for m in httpx.get(f"{config.OLLAMA_HOST}/api/ps", timeout=10).json().get("models", []):
        if _same_model(m.get("name"), model) or _same_model(m.get("model"), model):
            return float(m.get("size_vram", 0)), float(m.get("size", 0))
    raise RuntimeError(f"{model} did not appear in Ollama's loaded models")


def _layer_count(model: str) -> int:
    info = httpx.post(f"{config.OLLAMA_HOST}/api/show", json={"model": model}, timeout=10).json()
    for k, v in (info.get("model_info") or {}).items():
        if k.endswith(".block_count") and isinstance(v, int) and v > 0:
            return v + 1  # transformer blocks + output layer
    return 33  # typical for 7-9B models; calibration loop corrects any error


def unload_others(keep_model: str) -> None:
    """Unload every loaded Ollama model except `keep_model`, so switching
    brains doesn't leave the previous model occupying VRAM."""
    try:
        loaded = httpx.get(f"{config.OLLAMA_HOST}/api/ps", timeout=5).json().get("models", [])
        for m in loaded:
            name = m.get("name") or m.get("model")
            if name and not _same_model(name, keep_model):
                httpx.post(f"{config.OLLAMA_HOST}/api/generate",
                           json={"model": name, "keep_alive": 0}, timeout=30)
    except Exception:  # noqa: BLE001 — best effort
        pass


def _load_cache() -> dict:
    global _cache
    if _cache is None:
        try:
            _cache = json.loads(_CACHE_PATH.read_text()) if _CACHE_PATH and _CACHE_PATH.exists() else {}
        except Exception:  # noqa: BLE001
            _cache = {}
    return _cache


def _save_cache(cache: dict) -> None:
    if _CACHE_PATH is None:
        return
    try:
        _CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        _CACHE_PATH.write_text(json.dumps(cache, indent=2))
    except Exception:  # noqa: BLE001
        pass
