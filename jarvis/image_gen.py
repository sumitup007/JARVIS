"""Text-to-image generation.

Follows the house tool pattern (see knowledge.py): the public function
returns a short spoken-English sentence and never raises.

Providers (JARVIS_IMAGE_BACKEND):
- "local" (default): Stable Diffusion (SDXL-Turbo by default) on the local
  NVIDIA GPU via diffusers — free and offline. Its runtime and weights are
  installed in the background on first launch (image_setup.py); requests
  before that finishes get a progress reply. Loaded lazily on the first
  request and kept in memory afterwards.
- "gemini": Gemini image model via generateContent with IMAGE output.
- "openai": OpenAI Images API.
- "auto": local if a CUDA GPU is available, else Gemini if GEMINI_API_KEY
  is set, else OpenAI.

Images are saved as PNGs to the user's Pictures/JARVIS folder (next to
screenshots) and opened in the default image viewer.
"""

import base64
import datetime
import io
import os
import re
import threading
import time
from pathlib import Path

import httpx

from . import config, image_setup

IMAGE_DIR = Path.home() / "Pictures" / "JARVIS"
TIMEOUT_SEC = 120.0

# Narrow phrasing used by the fast path for local models without tool use:
# "draw a cat", "generate an image of a castle", "make me a picture of ...".
_IMAGE_REQUEST_RE = re.compile(
    r"^\s*(?:(?:hey\s+)?jarvis[,\s]+)?(?:please\s+|can you\s+|could you\s+)?"
    r"(?:(?:generate|create|make|draw|paint|render)\s+(?:me\s+)?(?:an?\s+)?"
    r"(?:image|picture|photo|drawing|painting|illustration)\s+(?:of\s+)?"
    r"|(?:draw|paint)\s+(?:me\s+)?)"
    r"(?P<prompt>.+?)[\s.!?]*$",
    re.IGNORECASE,
)


def match_image_request(text: str) -> str | None:
    """Return the image prompt if `text` is an explicit image request, else None."""
    m = _IMAGE_REQUEST_RE.match(text)
    if not m:
        return None
    prompt = m.group("prompt").strip()
    return prompt if len(prompt) >= 3 else None


def generate_image(prompt: str) -> str:
    prompt = (prompt or "").strip()
    if not prompt:
        return "Tell me what you'd like me to draw."

    backend = config.IMAGE_BACKEND
    if backend == "auto":
        if local_available():
            backend = "local"
        else:
            backend = "gemini" if config.GEMINI_API_KEY else "openai" if config.OPENAI_API_KEY else ""
    try:
        if backend == "local":
            if not image_setup.gpu_present():
                return "Local image generation needs an NVIDIA GPU."
            if not image_setup.ready():
                busy = image_setup.busy_message()
                if busy:
                    return busy
                image_setup.start()
                return ("Image generation needs a one-time download of about 10 gigabytes first. "
                        "I've started it in the background — the dashboard shows the progress, "
                        "and I'll tell you when it's ready.")
            if not local_available():
                return "Local image generation needs the CUDA build of PyTorch, which isn't working."
            png = _local(prompt)
        elif backend == "gemini":
            if not config.GEMINI_API_KEY:
                return "Image generation needs a GEMINI_API_KEY in the .env file."
            png = _gemini(prompt)
        elif backend == "openai":
            if not config.OPENAI_API_KEY:
                return "Image generation needs an OPENAI_API_KEY in the .env file."
            png = _openai(prompt)
        else:
            return ("Image generation needs an NVIDIA GPU, or a Gemini or OpenAI API key "
                    "in the .env file.")
    except httpx.HTTPStatusError as exc:
        return f"The image service refused that request: {_error_message(exc.response)}"
    except Exception as exc:  # noqa: BLE001
        return f"I couldn't generate that image: {exc}"

    if png is None:
        return "The image service didn't return a picture. It may have declined that prompt."

    IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]  # ms: no same-second overwrites
    path = IMAGE_DIR / f"image-{stamp}.png"
    path.write_bytes(png)
    try:
        os.startfile(path)  # noqa: S606 — open in the default viewer (Windows)
    except Exception:  # noqa: BLE001 — saving succeeded; opening is best-effort
        pass
    return f"Done. I've generated the image and saved it to {path}"


_local_pipe = None
_local_lock = threading.Lock()
_local_ok: bool | None = None
_last_used = 0.0  # time.monotonic() of the last local generation
_local_weights_bytes = 0  # size of the loaded pipeline's weights (dashboard RAM bar)


def local_available() -> bool:
    """True if diffusers and a CUDA-capable PyTorch are installed (cached).
    Never imports torch while background setup may still be replacing it."""
    global _local_ok
    if not image_setup.ready():
        return False
    if _local_ok is None:
        try:
            import diffusers  # noqa: F401
            import torch
            _local_ok = torch.cuda.is_available()
        except Exception:  # noqa: BLE001
            _local_ok = False
    return _local_ok


def _local(prompt: str) -> bytes | None:
    global _local_pipe, _last_used, _local_weights_bytes
    image_setup.fix_hf_tls()
    import torch
    from diffusers import AutoPipelineForText2Image

    with _local_lock:  # one generation at a time; also guards the lazy load
        if _local_pipe is None:
            try:
                # Offline only: setup already downloaded the weights, and a
                # download here would block the conversation for minutes.
                _local_pipe = AutoPipelineForText2Image.from_pretrained(
                    config.LOCAL_IMAGE_MODEL, local_files_only=True,
                    torch_dtype=torch.float16, variant="fp16")
            except OSError as exc:
                # The cached weights went missing: re-download in the background.
                image_setup.invalidate_weights()
                image_setup.start()
                raise RuntimeError("the image model files are missing, so I've started "
                                   "downloading them again — the dashboard shows the progress") from exc
            # Keep only the component currently running (text encoders, UNet,
            # VAE) on the GPU: ~5 GB peak instead of ~7 GB, so the image model
            # fits beside a capped local LLM on a 12 GB card.
            _local_pipe.enable_model_cpu_offload()
            _local_pipe.set_progress_bar_config(disable=True)
            _local_weights_bytes = sum(
                p.numel() * p.element_size()
                for c in _local_pipe.components.values() if isinstance(c, torch.nn.Module)
                for p in c.parameters())
        try:
            # Turbo models are distilled for few steps with no classifier-free guidance.
            image = _local_pipe(
                prompt=prompt,
                num_inference_steps=config.LOCAL_IMAGE_STEPS,
                guidance_scale=0.0,
            ).images[0]
        finally:
            # The weights are back in system RAM now (CPU offload), but PyTorch's
            # allocator keeps the GPU memory it used reserved for itself —
            # invisible to Ollama, which would then put fewer LLM layers on the
            # GPU. Hand it back.
            torch.cuda.empty_cache()
            _last_used = time.monotonic()
    _schedule_idle_unload()
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def _schedule_idle_unload() -> None:
    """Drop the image model after config.IMAGE_IDLE_UNLOAD_MIN idle minutes:
    with CPU offload its ~7 GB of weights sit in system RAM between pictures.
    The next picture reloads them from disk (a few seconds)."""
    minutes = config.IMAGE_IDLE_UNLOAD_MIN
    if minutes > 0:
        timer = threading.Timer(minutes * 60 + 1, _unload_if_idle)
        timer.daemon = True
        timer.start()


def _unload_if_idle() -> None:
    global _local_pipe
    with _local_lock:
        # Each generation schedules its own check; only the one that fires a
        # full idle period after the latest generation unloads anything.
        if _local_pipe is None or time.monotonic() - _last_used < config.IMAGE_IDLE_UNLOAD_MIN * 60:
            return
        _local_pipe = None
        import gc

        import torch
        gc.collect()
        torch.cuda.empty_cache()
    print(f"[Image] Unloaded the image model after {config.IMAGE_IDLE_UNLOAD_MIN:g} idle minutes")


def _gemini(prompt: str) -> bytes | None:
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{config.GEMINI_IMAGE_MODEL}:generateContent"
    )
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"responseModalities": ["TEXT", "IMAGE"]},
    }
    response = httpx.post(
        url, json=payload, timeout=TIMEOUT_SEC,
        headers={"x-goog-api-key": config.GEMINI_API_KEY},
    )
    response.raise_for_status()
    for candidate in response.json().get("candidates", []):
        for part in candidate.get("content", {}).get("parts", []):
            inline = part.get("inlineData") or part.get("inline_data")
            if inline and inline.get("data"):
                return base64.b64decode(inline["data"])
    return None


def _openai(prompt: str) -> bytes | None:
    response = httpx.post(
        "https://api.openai.com/v1/images/generations",
        json={"model": config.OPENAI_IMAGE_MODEL, "prompt": prompt, "size": "1024x1024", "n": 1},
        headers={"Authorization": f"Bearer {config.OPENAI_API_KEY}"},
        timeout=TIMEOUT_SEC,
    )
    response.raise_for_status()
    data = response.json().get("data") or [{}]
    b64 = data[0].get("b64_json")
    if b64:
        return base64.b64decode(b64)
    if data[0].get("url"):
        return httpx.get(data[0]["url"], timeout=TIMEOUT_SEC).content
    return None


def _error_message(response: httpx.Response) -> str:
    try:
        return response.json()["error"]["message"].split("\n")[0][:200]
    except Exception:  # noqa: BLE001
        return f"HTTP {response.status_code}"
