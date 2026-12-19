# Evaluation results

One run per case, Qwen3.5-9B on an L4, four cases at once, 17 December 2026. These are development numbers, not final ones.

| File | Version | Dev success | Tool recall | p50 / p95 |
|---|---|---|---|---|
| `20261216T224559266984Z_dev_evals-live-single.json` | `single-v1` | 51% | 79% | 58 / 91 s |
| `20261216T233556792399Z_dev_evals-live-single.json` | `single-v4` | 69% | 92% | 91 / 149 s |
| `20261218T164804154555Z_dev_evals-live-single.json` | `single-v4`, replayed, with escalation rules in code | 69% | 93% | 90 / 130 s |

The third run reuses the saved answers of the second, so only our own code differs. The fair comparison is the 65% that the second run scores when replayed. Escalation recall went from 75% to 100% and forbidden proposals from 14% to 10%.

Known limits of the first two runs:

- **v4 does not replay exactly.** SUB-020 and ESC-008 reached the 120-second limit after model calls that timed out and were retried. The saved answers only hold the time of the last attempt, so a replay goes on, finds no saved answer and scores 65%. Latency now includes failed attempts, so later runs should replay.
- Both cases count as solved only because giving up means escalating, which was the expected answer.
- Four cases share the GPU, so latency and cost per case are higher than for one case alone.
- ESC-020 expects the type `DUP`, which nothing in the case shows. The label needs a fix.
