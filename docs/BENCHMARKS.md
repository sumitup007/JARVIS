# Local model benchmarks

Measured on this machine (GTX 1080 8GB, Windows 10) via Ollama 0.30.10 on 2026-07-10.
"Cold" = first call after the model is unloaded (includes loading into VRAM).
"Warm" = model already resident. Voice replies need roughly 40-80 output tokens,
so anything above ~30 tok/s feels instant when spoken.

| Model         | Size   | Cold first reply | Warm reply | Generation | Prompt ingest | Verdict |
|---------------|--------|------------------|------------|------------|---------------|---------|
| llama3.2:1b   | 1.3 GB | 6.7 s            | 1.3 s      | 118 tok/s  | 3954 tok/s    | Fastest; fine for quick commands, weakest reasoning |
| qwen2.5:1.5b  | 1.0 GB | 3.3 s            | 0.6 s      | 89 tok/s   | 3611 tok/s    | Best snappiness-to-quality ratio of the tiny models |
| llama3.2:3b   | 2.0 GB | 12.2 s           | 2.1 s      | 65 tok/s   | 2812 tok/s    | Default — best balance of quality and speed |
| gemma3:4b     | 3.3 GB | 12.2 s           | 3.3 s      | 48 tok/s   | 33 tok/s (!)  | Strongest quality, but very slow prompt ingest on this GPU — noticeably laggy as conversation history grows |

## Conclusions

- **This system handles all four models comfortably.** Nothing came close to
  timing out, and VRAM (8 GB) fits each of them fully.
- **Default stays `llama3.2:3b`** — good replies at 65 tok/s with a ~2s warm
  turnaround.
- **Switch to `qwen2.5:1.5b` or `llama3.2:1b`** from the dashboard when you want
  near-instant responses and the questions are simple.
- **`gemma3:4b` caveat:** generation speed is fine, but prompt ingestion runs at
  only ~33 tok/s here (its vision-capable architecture doesn't fit this GPU as
  efficiently), so each turn adds seconds as the chat history grows. Use it for
  single, quality-sensitive questions rather than long conversations.
- The previously installed `qwen3-vl:30b` (19 GB) needs ~19 GB of memory versus
  the 8 GB available on this GPU; it spills to CPU and times out — not usable
  here, which is why it isn't offered as a backend.

Reproduce with: `scratchpad bench script → /api/chat, stream:false, keep_alive:0 between models; tokens/sec = eval_count / eval_duration.`
