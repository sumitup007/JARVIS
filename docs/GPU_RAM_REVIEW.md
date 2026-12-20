# GPU vs system RAM review

**Scope.** How JARVIS splits the RTX 3060's 12 GB of GPU memory and the PC's
32 GB of system RAM between three things:
- the local brain (Ollama);
- the screen agent's vision model;
- the local image model (SDXL-Turbo).

The baseline is `main` at c46a4cf.

**Files reviewed:**
- `jarvis/ollama_vram.py`;
- `jarvis/brain.py` (warm-up and the Ollama chat path);
- `jarvis/screen_agent.py` (`_call_model` and the end of a task);
- `jarvis/image_gen.py` and `jarvis/image_setup.py`;
- `jarvis/dashboard.py` (`_memory_breakdown`) and `jarvis/web/dashboard.html`
  (the memory bars);
- `jarvis/config.py`.

**Method.** Measurements were taken on this PC against Ollama 0.31.2: each
model's size and GPU share from `/api/ps`, and prompt length from
`prompt_eval_count`. Load times are from [BENCHMARKS.md](BENCHMARKS.md).

**Things that check out** (verified, no findings):
- **The cap mechanism.** Ollama has no per-model gigabyte limit, only
  `num_gpu` (how many layers go on the GPU). Measuring `size_vram` for a
  given layer count is the only reliable way to hold a cap.
- **Brain switches.** `unload_others` frees the previous brain's GPU memory
  before the next brain loads.
- **The image model fits beside the brain.** SDXL-Turbo runs with
  `enable_model_cpu_offload()`, which keeps only the running component on the
  GPU: about 5 GB at peak instead of about 7 GB. A capped 6 GB brain and an
  image therefore fit on 12 GB together.
- **No UI freezes.** Every caller of `options_for` runs off the UI thread,
  which matters because it can block during a calibration.
- **Failed calibrations.** A failed calibration falls back to running
  uncapped, and isn't retried on every request.

---

## Findings (most severe first)

All findings are fixed in this change.

### 1. Ollama's default context cut the brain's instructions in half
- **File:** `jarvis/brain.py:1013-1018` (`_ask_ollama`), and every other
  Ollama request.
- **Defect:** no request set `num_ctx`, so Ollama used its default context of
  4,096 tokens. The system prompt plus about 40 tool definitions come to about
  4,300 tokens before any conversation history. Ollama doesn't refuse a prompt
  that's too long; it silently truncates it.
- **Failure scenario (measured):** with the default context, the brain's
  request evaluated **2,050** prompt tokens. With `num_ctx` 8192 the same
  request evaluated **4,326**. On every local-model question, more than half
  of the prompt never reached the model: instructions, tool definitions or
  recent conversation. A model working from a damaged prompt looks like a
  weak model, not a configuration bug.
- **Fix:** `config.OLLAMA_NUM_CTX` (default 8192, set with
  `JARVIS_OLLAMA_NUM_CTX`), sent with every local request through
  `ollama_vram.options_for()`.
  - Measured cost: qwen3.5:9b goes from 5.21 to 5.33 GB, and llama3.2:3b
    from 2.38 to 2.89 GB. Both still fit under the 6 GB cap.
  - 8,192 tokens also leave room for the benchmark's long-history case
    (~2,600 tokens of conversation) on top of the instructions.

### 2. Brain and screen agent loaded the same model with different options
- **File:** `jarvis/screen_agent.py:331-334` (`_call_model`),
  `jarvis/brain.py:1013-1018`.
- **Defect:** the screen agent sent `num_ctx: 8192` and `keep_alive: "10m"`;
  the brain sent neither.
  - `num_ctx` is a load-time option. When it changes, Ollama unloads the model
    and loads it again.
  - The VRAM cap was calibrated at the brain's 4,096-token context. At the
    agent's 8,192, the bigger KV cache pushed a split model past the cap the
    calibration was meant to hold.
- **Failure scenario:** take qwen3.5:9b as the brain. It's also the first
  local vision model in `JARVIS_AGENT_LOCAL_VISION_MODELS`.
  1. "Take over and …" reloads the model for the agent's first step.
  2. Your next question to the brain reloads it again.

  Each reload costs about the cold-start penalty in BENCHMARKS.md: 18.1 s
  cold against 3.2 s warm for qwen3.5:9b.
- **Fix:** load options now come from one place.
  - `ollama_vram.options_for(model)` returns `num_ctx` (plus `num_gpu` when
    the model needs a split) for chat, warm-up (`ollama_vram.load`) and the
    agent alike.
  - The agent only adds `temperature`, which doesn't trigger a reload.
  - `keep_alive` comes from `ollama_vram.keep_alive()` everywhere.
  - A test checks that the agent's and the brain's requests carry identical
    load options.

### 3. PyTorch kept the image model's GPU memory after every picture
- **File:** `jarvis/image_gen.py:166-180` (`_local`).
- **Defect:** with CPU offload, the weights go back to system RAM after a
  picture. PyTorch's caching allocator, though, keeps the GPU memory it used
  (up to the ~5 GB peak) reserved for itself. Nothing released it until
  JARVIS exited.
- **Failure scenario:** after the first picture, JARVIS's process holds
  gigabytes of GPU memory it isn't using. Ollama counts that memory as taken,
  so the next model load fits fewer layers on the GPU, and every reply after
  that is slower.
- **Fix:** `torch.cuda.empty_cache()` runs in a `finally` block after every
  generation, and again after the idle unload (finding 7).

### 4. The cap is per model, so three models could fill the card together
- **File:** `jarvis/screen_agent.py:343-354` (`_give_back_gpu`) and
  `jarvis/screen_agent.py:496-502` (the end of a task).
- **Defect:** the 6 GB cap limits each Ollama model separately. Suppose the
  screen agent borrows a different vision model from the brain's (brain
  llama3.2:3b, agent qwen3.5:9b). Both stay loaded until the agent's 10-minute
  keep-alive runs out. An image request on top adds the image model's peak.
- **Failure scenario:** llama3.2:3b (2.9 GB) + qwen3.5:9b (5.3 GB) +
  SDXL-Turbo (~5 GB peak) ≈ 13 GB asked of a 12 GB card, before Windows and
  the CUDA contexts take their share. Ollama starts moving layers to system
  RAM, and the image model competes for whatever's left.
- **Fix:** when a screen task that used another local model finishes, it
  unloads that model and reloads the brain's.
  - This happens after the task has reported back, so you aren't kept
    waiting.
  - It's skipped when another task using the same model has already started.

### 5. Calibration accepted a first guess that fit, even when more layers fit
- **File:** `jarvis/ollama_vram.py:86-122` (`_calibrate`).
- **Defect:** the old loop guessed a layer count by dividing the cap by the
  model's average layer size. It then only ever stepped down, while the
  model was over the cap, for up to 6 reloads.
  - The average spreads the fixed buffers over every layer, so it
    overestimates what one more layer costs. When the guess fit, it was
    accepted without trying a higher count.
  - If six probes weren't enough, it returned the next guess without
    measuring it.
- **Failure scenario (worked example):** take 0.3 GB of fixed GPU buffers, 0.2
  GB per layer, and an average of 0.25 GB per layer.
  - The first guess is 24 layers, which measures 5.1 GB. It fits, so it's
    kept.
  - But 28 layers (5.9 GB) also fit. The 4 extra layers run from system RAM
    on every reply, permanently, because the result is cached.
- **Fix:** an interpolation search.
  - It keeps the best measured fit and the closest measured overshoot.
    Because GPU memory grows roughly linearly per layer, it interpolates
    between the two.
  - It stops when they're one layer apart, and makes at most 7 reloads.
  - A simulated 37-layer model reaches its best split (27 layers) within that
    budget.

### 6. The brain's model was unloaded after 5 idle minutes
- **File:** `jarvis/brain.py:1017-1018`, `jarvis/ollama_vram.py:47-54`.
- **Defect:** brain requests didn't set `keep_alive`, so Ollama's default of
  5 minutes applied.
- **Failure scenario:** ask something, pause for 6 minutes, ask again. The
  second answer waits for the whole model to load: 18.1 s instead of 3.2 s
  for qwen3.5:9b.
- **Fix:** every request sets `keep_alive`, from `JARVIS_OLLAMA_KEEP_ALIVE`
  (default 30m; `-1` keeps the model loaded for as long as JARVIS runs).

### 7. One picture tied up ~7 GB of system RAM for good
- **File:** `jarvis/image_gen.py:186-210`.
- **Defect:** CPU offload keeps the whole SDXL-Turbo pipeline in JARVIS's
  RAM between pictures, and nothing ever dropped it.
- **Failure scenario:** one "draw a fox" in the morning leaves about 7 GB of
  RAM taken for the rest of the day.
- **Fix:** after `JARVIS_IMAGE_IDLE_UNLOAD_MIN` idle minutes (default 10),
  the pipeline is dropped and garbage-collected.
  - The next picture reloads it from disk, which adds a few seconds.
  - Each picture schedules its own check, and only the check that fires a
    full idle period after the latest picture unloads anything.

### 8. Calibration results ignored the context size
- **File:** `jarvis/ollama_vram.py:70`.
- **Defect:** results were cached under `model@capGB`. But the KV cache, and
  so the VRAM each layer costs, grows with the context size.
- **Failure scenario:** change `JARVIS_OLLAMA_NUM_CTX` (as finding 1 does, from
  4,096 to 8,192) and the old size's split gets reused. After an increase the
  model goes over the cap; after a decrease, GPU memory goes unused.
- **Fix:** the key is now `model@capGB@ctx`, so a changed context gets
  calibrated once more.

### 9. The dashboard hid the cap and where the image model lives
- **File:** `jarvis/dashboard.py:65-119` (`_memory_breakdown`) and
  `jarvis/web/dashboard.html:2251-2280` (`renderMemory`).
- **Defect:**
  - the GPU bar didn't mark the cap;
  - the image model's ~7 GB of RAM was counted as "JARVIS";
  - the image model's GPU entry showed whatever PyTorch had reserved, even
    while it was idle.
- **Failure scenario:** the HUD couldn't tell you whether the brain was within
  its cap, or that JARVIS's large RAM figure was really the image model.
- **Fix:**
  - an orange cap marker and a legend on the GPU bar (`vram_cap_gb` in the
    payload);
  - the image model gets its own RAM segment (the size of its weights,
    subtracted from JARVIS's own figure);
  - its GPU entry appears only while it actually holds at least 50 MB.

## Not changed (recommendations)

- **Turn on Ollama's flash attention and an 8-bit KV cache.**
  - Set `OLLAMA_FLASH_ATTENTION=1` and `OLLAMA_KV_CACHE_TYPE=q8_0` as Windows
    environment variables, then restart Ollama.
  - They're server-wide settings that affect every Ollama client on the PC,
    which is why JARVIS doesn't set them itself.
  - They roughly halve the KV cache, so 8,192 tokens of context cost about
    what 4,096 did.
  - Afterwards, delete `jarvis_data/vram_calibration.json` so models get
    calibrated again.
- **The cap counts the model, not the process.** `size_vram` doesn't include
  the CUDA context and runtime buffers (a few hundred MB per process), so the
  GPU's real total is a little above the GPU bar's sum. Leave about 1 GB of
  headroom when you raise `JARVIS_OLLAMA_MAX_VRAM_GB`.
- **Watch the prompt grow.** The instructions are about 4,300 tokens and grow
  with every new tool. Past about 6,000 tokens, 8,192 leaves little room for
  conversation history. If that happens, raise `JARVIS_OLLAMA_NUM_CTX`, or
  send each request only the tools it needs.

## Verdict

**Finding 1 mattered most.** Every local-model answer was produced with more
than half of its prompt missing.

**Findings 2–4** were the GPU being shared badly:
- reloads whenever the brain and the screen agent took turns;
- memory held after a picture;
- models doubled up on the card.

**Findings 5–9** make the split efficient and visible.

On this PC today, every installed model fits under the cap whole (qwen3.5:9b
is 5.3 GB at 8,192 tokens), so findings 5 and 8 only matter for larger models.
With these fixes, the default setup runs entirely on the GPU, and the image
model borrows its share only while it's drawing.

**Tests.** `tests/test_review_fixes.py` covers:
- the calibration search;
- shared load options and `keep_alive`;
- the GPU hand-back.
