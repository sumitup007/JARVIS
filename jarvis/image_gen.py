"""Text-to-image generation.

Follows the house tool pattern (see knowledge.py): the public function
returns a short spoken-English sentence and never raises.

Providers (JARVIS_IMAGE_BACKEND):
- "local" (default): Stable Diffusion (SDXL-Turbo by default) on the local
  NVIDIA GPU via diffusers — free and offline. Loaded lazily on the first
  request and kept in VRAM afterwards.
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
from pathlib import Path

import httpx

from . import config

IMAGE_DIR = Path.home() / "Pictures" / "JARVIS"
TIMEOUT_SEC = 120.0

# Narrow phrasing used by the local-model fast path (Ollama has no tool use):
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
            if not local_available():
                return "Local image generation needs an NVIDIA GPU with the CUDA build of PyTorch."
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
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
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


def local_available() -> bool:
    """True if diffusers and a CUDA-capable PyTorch are installed (cached)."""
    global _local_ok
    if _local_ok is None:
        try:
            import diffusers  # noqa: F401
            import torch
            _local_ok = torch.cuda.is_available()
        except Exception:  # noqa: BLE001
            _local_ok = False
    return _local_ok


_hf_tls_fixed = False


def _fix_hf_tls() -> None:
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


def prefetch_local_model() -> None:
    """Download the local model weights without loading them (used by the
    launcher). Raises if the weights aren't in the cache afterwards, so the
    launcher never records a download that didn't happen."""
    _fix_hf_tls()
    from diffusers import DiffusionPipeline
    from huggingface_hub import hf_hub_download

    DiffusionPipeline.download(config.LOCAL_IMAGE_MODEL, variant="fp16")
    hf_hub_download(config.LOCAL_IMAGE_MODEL, "model_index.json", local_files_only=True)


def _local(prompt: str) -> bytes | None:
    global _local_pipe
    _fix_hf_tls()
    import torch
    from diffusers import AutoPipelineForText2Image

    with _local_lock:  # one generation at a time; also guards the lazy load
        if _local_pipe is None:
            kwargs = {"torch_dtype": torch.float16, "variant": "fp16"}
            try:
                # Offline first: the launcher pre-downloads the weights, so the
                # online revision check is unnecessary.
                _local_pipe = AutoPipelineForText2Image.from_pretrained(
                    config.LOCAL_IMAGE_MODEL, local_files_only=True, **kwargs)
            except OSError:  # not cached yet: download it
                _local_pipe = AutoPipelineForText2Image.from_pretrained(
                    config.LOCAL_IMAGE_MODEL, **kwargs)
            # Keep only the component currently running (text encoders, UNet,
            # VAE) on the GPU: ~5 GB peak instead of ~7 GB, so the image model
            # fits beside a capped local LLM on a 12 GB card.
            _local_pipe.enable_model_cpu_offload()
            _local_pipe.set_progress_bar_config(disable=True)
        # Turbo models are distilled for few steps with no classifier-free guidance.
        image = _local_pipe(
            prompt=prompt,
            num_inference_steps=config.LOCAL_IMAGE_STEPS,
            guidance_scale=0.0,
        ).images[0]
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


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
