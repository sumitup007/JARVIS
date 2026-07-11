"""Real, locally-observed AI usage — no fabricated numbers.

Gemini and Ollama token counts come straight from their own API responses
(brain.py accumulates them). OpenAI usage, if configured, comes from OpenAI's
organization usage API — this requires an Admin key (sk-admin-...), since a
regular project API key cannot query aggregate usage.

Claude session/weekly usage (as shown in Claude Code's own UI) is not exposed
by any public API, so it's intentionally not attempted here.
"""

import time

import httpx

from . import config


def fetch_openai_usage() -> dict:
    if not config.OPENAI_ADMIN_KEY:
        return {"available": False, "note": "No OPENAI_ADMIN_KEY set in .env"}

    try:
        start_of_day = int(time.time() // 86400) * 86400
        response = httpx.get(
            "https://api.openai.com/v1/organization/usage/completions",
            params={"start_time": start_of_day, "bucket_width": "1d"},
            headers={"Authorization": f"Bearer {config.OPENAI_ADMIN_KEY}"},
            timeout=10.0,
        )
        response.raise_for_status()
        data = response.json()

        total_input = 0
        total_output = 0
        for bucket in data.get("data", []):
            for result in bucket.get("results", []):
                total_input += result.get("input_tokens", 0) or 0
                total_output += result.get("output_tokens", 0) or 0

        return {
            "available": True,
            "input_tokens": total_input,
            "output_tokens": total_output,
            "total_tokens": total_input + total_output,
        }
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "note": f"OpenAI usage error: {exc}"}
