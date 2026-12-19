# Local model benchmarks

Measured on this machine (RTX 3060 12 GB, Windows 10) via Ollama on 2026-12-18,
the way JARVIS runs models: thinking disabled for thinking-capable models,
temperature 0, and the 6 GB per-model VRAM cap (`JARVIS_OLLAMA_MAX_VRAM_GB`).

- **Cold** = first reply after the model was unloaded (includes loading it).
- **Warm** = a ~120-token spoken-style reply with the model resident.
- **Long-history reply** = a reply with ~2,600 tokens of prior conversation in
  context, as happens deep into a chat.
- **Quality** = 10 questions with checkable answers (arithmetic, trick
  questions, date reasoning, letter counting, exact-format instructions).

| Model        | Loaded (GPU) | Cold    | Warm  | Generation | Prompt ingest | Long-history reply | Quality |
|--------------|--------------|---------|-------|------------|---------------|--------------------|---------|
| llama3.2:1b  | 1.4 GB       | 57 s *  | 2.8 s | 101 tok/s  | 7017 tok/s    | 3.3 s              | 4/10    |
| qwen2.5:1.5b | 1.1 GB       | 5.3 s   | 2.8 s | 93 tok/s   | 4151 tok/s    | 3.0 s              | 4/10    |
| llama3.2:3b  | 2.4 GB       | 11.8 s  | 2.7 s | 79 tok/s   | 2501 tok/s    | 3.9 s              | 6/10    |
| gemma3:4b    | 2.7 GB       | 52 s *  | 3.2 s | 62 tok/s   | 254 tok/s     | 13.1 s             | 8/10    |
| qwen3.5:9b   | 5.2 GB       | 18.1 s  | 3.2 s | 39 tok/s   | 1366 tok/s    | 5.4 s              | 8/10    |

\* Inflated: measured while a 6.6 GB model download was saturating the disk.

## Conclusions

- **qwen3.5:9b is the new quality pick**: ties gemma3:4b on the quality suite
  but handles long conversations ~2.5x faster (5.4 s vs 13.1 s), and fits
  entirely within the 6 GB VRAM cap (5.2 GB loaded).
- **llama3.2:3b** remains the best all-rounder for snappy replies.
- **qwen2.5:1.5b / llama3.2:1b** are fastest but fail most reasoning
  questions — fine for quick commands only.
- **Removed: qwen3-vl:30b.** 18 GB loaded, only half fit on the GPU; 112 s cold
  start, 8.7 s warm replies at 20 tok/s, and it failed the quality suite
  (empty answers). Replaced by qwen3.5:9b.

Reproduce with the scratch benchmark (`/api/chat`, `stream:false`,
`think:false`, model unloaded via `keep_alive:0` between models; tokens/sec =
`eval_count / eval_duration`).
