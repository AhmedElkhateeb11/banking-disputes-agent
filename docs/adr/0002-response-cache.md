# ADR 0002: Cache model responses, and label replays

Status: accepted, 2026-12-16. Built in `services/agent/model.py`.

## Context
Models run on one Colab GPU with a limited number of compute units. The same eval cases run many times. Reported numbers need five independent runs per case, and the professor may ask us to reproduce any of them.

## Options
1. No cache: honest, but every rerun costs GPU time.
2. Cache by prompt only: cheap, but five runs would return one answer five times, so the consistency score would be meaningless.
3. Cache by prompt and run index: reruns are free and the five samples stay independent.

## Decision
Option 3. The key is a hash of model, quantization, serving engine version, prompt version, full messages, tool schemas, sampling settings and run index.

- Each entry stores the response, original latency, token counts, GPU type and time.
- A replayed result is marked `replayed` and reports the original latency.
- Entries live in append-only files, one per model, in `results/model_answers/`. They are committed, so a fresh clone can replay them, and copied to Google Drive as a backup. `MODEL_CACHE_DIR` changes the folder. The answers of the current versions are in the folder itself, those recorded on the L4 for older versions in `l4/`: the same question can have another answer on another GPU, and one folder must hold only one. A changed input makes a new key.
- Errors and timeouts are not cached. In CI a missing entry fails and never calls a model.

## Consequences
- Reproducing a number does not need a GPU, as long as the cache files are available.
- Changing a prompt or a tool schema invalidates the entries that use it, which is intended.
- A cache cannot answer an unseen case, so the demo still needs a live model.
- No measurement supports this yet. Record the hit rate and the compute units saved after the first full eval run.
