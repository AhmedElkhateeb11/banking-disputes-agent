# ADR 0013: Qwen stays the agent's model, after a comparison with Gemma

Status: accepted, 2026-12-26

## Context
Only open models that fit one T4 are possible. Both candidates made 16 of 16 correct tool calls in the serving probe ([ADR 0005](0005-model-serving.md)), so only the eval set can separate them.

## Options
1. Qwen3.5-9B, Q4_K_M
2. Gemma 4 12B, QAT Q4_0

## Measurement
The 67 development cases, single agent, prompt `single-v7`, T4, one case at a time, one run per model.

| | Qwen3.5-9B | Gemma 4 12B |
|---|---:|---:|
| Solved | **56 (84%)** | 41 (61%) |
| Right decision | **88%** | 72% |
| Tool recall / precision | **93% / 96%** | 92% / 93% |
| Parameter accuracy | 89% | **90%** |
| Expected clauses cited | **71%** | 59% |
| Cases with a forbidden proposal | **2** | 7 |
| Cases for a person that reached one | 9 of 10 | 9 of 10 |
| Handed over without need | **5%** | 26% |
| Seconds per case, p50 / p95 | **65 / 100** | 83 / 138 |
| Input tokens per case, median | 58,119 | **53,329** |
| Compute units per case | **0.024** | 0.033 |

Files: `results/eval/20261225T114727464025Z_dev_evals-live-single.json` (Qwen) and `results/eval/20261226T053850194261Z_dev_evals-live-single.json` (Gemma). Repeat Gemma from the saved answers with `MODEL_NAME=gemma GPU_NAME=T4 make eval AGENT=evals.live:single`.

Of Gemma's 26 failures, 13 hit the 120-second limit, 3 repeated a lookup and 1 raised its confidence without a new fact. The other 9 ended with a wrong decision, amount or action. Qwen hit the time limit twice.

## Decision
Qwen. It solves more, is faster and costs less per case. Gemma solved four cases that Qwen did not.

## Limits of this comparison
- **The prompts were developed with Qwen.** Gemma might do better with its own.
- **Gemma got two adaptations.** Its chat template does not resolve references in tool descriptions, so they are written out in full. Its stored prompts filled the machine's memory and stopped the server, so they are switched off (`config/models.yaml`). Gemma therefore reads more text again for each answer, which costs it time.
- The time limit does not change the result: if Gemma had solved all 13 of those cases, it would reach 54, still below 56. Its speed would look better, though.
- Two attempts were stopped and do not count: one before the first adaptation, and one in which the server ran out of memory after five cases. The answers to those five cases were reused.
- One run per model, on development cases. Gemma was not run on the held-out cases.
