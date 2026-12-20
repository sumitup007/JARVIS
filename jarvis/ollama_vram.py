"""Split a local Ollama model between GPU memory and system RAM.

Ollama has no "max VRAM in GB" setting; what it exposes is `num_gpu`, the
number of model layers offloaded to the GPU (the rest run from system RAM on
the CPU). So each model is calibrated once, at the context size JARVIS uses
(config.OLLAMA_NUM_CTX — the KV cache grows with it, so a split measured at
another size is wrong):

1. Load it normally. If its VRAM footprint is already within the cap, no
   option is needed.
2. Otherwise search for the most layers that fit: measure a load, then
   interpolate between the closest fitting / non-fitting measurements (VRAM
   grows by roughly the same amount per layer) until they're one layer apart.
   Fills the cap instead of stopping at the first split that fits.

Results are saved to jarvis_data so calibration happens once per model, cap
and context size, not on every launch. Every request for that model (chat,
warm-up, screen agent) must then carry the same options, or Ollama reloads it
with a different split — options_for() is the one place they come from.
"""

import json
import math
import threading

import httpx

from . import config

_GB = 1024**3
_CACHE_PATH = config.VRAM_CALIBRATION_PATH
MAX_PROBES = 7  # model reloads per calibration, after the first full load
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


def keep_alive() -> int | str:
    """config.OLLAMA_KEEP_ALIVE as Ollama wants it: a number of seconds
    (negative = forever) or a duration string like "30m"."""
    value = config.OLLAMA_KEEP_ALIVE
    try:
        return int(float(value))
    except ValueError:
        return value


def _base_options() -> dict:
    return {"num_ctx": config.OLLAMA_NUM_CTX} if config.OLLAMA_NUM_CTX > 0 else {}


def options_for(model: str) -> dict:
    """Ollama `options` for every request to `model`: the shared context size,
    plus num_gpu if that's needed to keep it within config.OLLAMA_MAX_VRAM_GB.
    Blocking on first use per model (calibration loads the model a few
    times) — call off the UI thread."""
    base = _base_options()
    limit_gb = config.OLLAMA_MAX_VRAM_GB
    if limit_gb <= 0:
        return base
    key = f"{model}@{limit_gb:g}GB" + (f"@{base['num_ctx']}ctx" if base else "")
    with _lock:
        if key in _failed:
            return base
        cache = _load_cache()
        if key not in cache:
            try:
                cache[key] = _calibrate(model, limit_gb * _GB, base)
            except Exception as exc:  # noqa: BLE001 — a failed calibration must not break chat
                print(f"[VRAM] {model}: calibration failed ({exc}); running without a VRAM cap")
                _failed.add(key)
                return base
            _save_cache(cache)
        return {**base, **cache[key]}


def _calibrate(model: str, limit: float, base: dict) -> dict:
    """{} if all of `model` fits in `limit` bytes of VRAM, else {"num_gpu": n}
    with the most layers that do (measured)."""
    vram, size = _load_and_measure(model, base)
    if vram <= limit:
        print(f"[VRAM] {model}: {vram / _GB:.1f} GB fits within the cap — no limit needed")
        return {}

    layers = _layer_count(model)
    # A layer's real cost is its weights plus its slice of the KV cache; the
    # average below also spreads the fixed buffers over every layer, so it
    # overestimates — steps based on it undershoot, never overshoot.
    avg = size / layers
    fit, fit_vram = 0, None             # most layers measured to fit (0 = all on CPU)
    over, over_vram = layers, None      # fewest layers known not to fit
    if vram >= size:                    # Ollama put every layer on the GPU
        over_vram = vram
    guess = int(limit / avg)
    for _ in range(MAX_PROBES):
        if over - fit <= 1:
            break
        n = min(max(guess, fit + 1), over - 1)
        measured, _ = _load_and_measure(model, {**base, "num_gpu": n})
        print(f"[VRAM] {model}: num_gpu={n} -> {measured / _GB:.2f} GB on GPU")
        if measured <= limit:
            fit, fit_vram = n, measured
        else:
            over, over_vram = n, measured
        if fit_vram is not None and over_vram is not None and over_vram > fit_vram:
            per_layer = (over_vram - fit_vram) / (over - fit)
            guess = fit + int((limit - fit_vram) / per_layer)
        elif fit_vram is not None:
            guess = fit + max(1, int((limit - fit_vram) / avg))
        else:
            guess = over - max(1, math.ceil((over_vram - limit) / avg))
    print(f"[VRAM] {model}: {fit} of {layers} layers on the GPU, the rest in system RAM")
    return {"num_gpu": fit}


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
    return 33  # typical for 7-9B models; the search corrects any error


def load(model: str) -> None:
    """Load `model` into memory now (calibrating first if it's new), with
    exactly the options every later request will send."""
    httpx.post(
        f"{config.OLLAMA_HOST}/api/generate",
        json={"model": model, "prompt": "", "options": options_for(model), "keep_alive": keep_alive()},
        timeout=config.OLLAMA_TIMEOUT_SEC,
    ).raise_for_status()


def unload(model: str) -> None:
    """Free `model`'s GPU memory and RAM now (best effort)."""
    try:
        httpx.post(f"{config.OLLAMA_HOST}/api/generate", json={"model": model, "keep_alive": 0}, timeout=30)
    except Exception:  # noqa: BLE001
        pass


def unload_others(keep_model: str) -> None:
    """Unload every loaded Ollama model except `keep_model`, so switching
    brains doesn't leave the previous model occupying VRAM."""
    try:
        loaded = httpx.get(f"{config.OLLAMA_HOST}/api/ps", timeout=5).json().get("models", [])
    except Exception:  # noqa: BLE001 — best effort
        return
    for m in loaded:
        name = m.get("name") or m.get("model")
        if name and not _same_model(name, keep_model):
            unload(name)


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
