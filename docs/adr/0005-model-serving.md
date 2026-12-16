# ADR 0005: Serve one model at a time on a Colab L4 with llama.cpp

Status: accepted, 2026-12-16

## Context
We have open models only, no budget beyond the existing Colab units, and one GPU at a time. Code on the PC must be able to call the model.

## Options
1. vLLM: higher throughput with many users, but larger weights and slower start.
2. Ollama: simple, but it hides the chat template and engine version we need in the cache key.
3. llama.cpp with its prebuilt CUDA server: small quantized files, a pinned build, tool calling and JSON schemas.

Options 1 and 2 were rejected on these grounds and were not measured.

## Decision
Option 3, pinned in `config/models.yaml` by checksum. The server listens on the Colab machine's localhost, and the PC reaches it through an SSH port forward, so there is no public address.

## Measurement
One L4 session, git `a41f59b`. The files are in `results/serving/`; the probe is `scripts/serving_probe.py`.

| Model | Correct tool calls | GPU memory | Output tokens/s | Seconds per request, 4 at once | Download | Load |
|---|---|---|---|---|---|---|
| Qwen3.5-9B Q4_K_M | 16/16 | 7.5 of 23.0 GB | 44.5 | 2.15 | 54 s | 4 s |
| Gemma 4 12B QAT Q4_0 | 16/16 | 10.0 GB | 32.2 | 3.11 | 45 s | 4 s |
| gpt-oss-20b MXFP4 | 16/16 | 12.1 GB | 81.2 | 1.37 | 101 s | 6 s |

The Colab CLI reported 2.73 compute units per hour for the L4.

## Consequences
- The probe is an easy, single-step request of about 3,000 tokens. It shows that tool calling works, not that a model investigates well. The eval set decides that.
- gpt-oss-20b got two easy judging questions right. Its agreement with human labels still has to be measured.
- Estimate, not a measurement: 51 cases at 10 model calls each is about 18 minutes with Qwen, or 0.8 units. Five runs take about 1.5 hours, or 4 units.
- Weights download in under two minutes, so keeping copies on Drive saves little. `--save-to-drive` exists but has not been tested.
- The T4 was not measured.
