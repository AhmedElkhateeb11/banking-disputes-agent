# Evaluation results

One run per case, Qwen3.5-9B on an L4, four cases at once, 17 December 2026. These are development numbers, not final ones.

| File | Version | Dev success | Tool recall | p50 / p95 |
|---|---|---|---|---|
| `20261216T224559266984Z_dev_evals-live-single.json` | `single-v1` | 51% | 79% | 58 / 91 s |
| `20261216T233556792399Z_dev_evals-live-single.json` | `single-v4` | 69% | 92% | 91 / 149 s |
| `20261218T164804154555Z_dev_evals-live-single.json` | `single-v4`, replayed, with escalation rules in code | 69% | 93% | 90 / 130 s |
| `20261218T173220209607Z_dev_evals-live-single.json` | `single-v4`, replayed, with the missing answers recorded | 73% | 93% | 90 / 130 s |

The third run reuses the saved answers of the second, so only our own code differs. The fair comparison is the 65% that the second run scores when replayed. Escalation recall went from 75% to 100% and forbidden proposals from 14% to 10%.

The fourth run differs from the third in two cases, SUB-020 and ESC-008. Their missing answers were recorded in a 6-minute L4 session (0.27 units), so the model no longer counts as unavailable there. ESC-008 also now gives the right reason, because the amount limit uses the bank's amount when the model's sum is zero.

## single-v5, 20 December 2026

Dates are compared in code. See [RCA 1](../../docs/rca/0001-date-limits.md).

| File | Version | Success | Forbidden proposals | p50 / p95 |
|---|---|---|---|---|
| `20261219T235251417159Z_train_evals-live-single.json` | `single-v4`, train | 65% | 16% | 93 / 127 s |
| `20261220T172332417004Z_train_evals-live-single.json` | `single-v5`, train | 86% | 2% | 74 / 134 s |
| `20261220T181204686032Z_dev_evals-live-single.json` | `single-v5`, dev, time distorted | 71% | 4% | 94 / 131 s |
| `20261220T182820303078Z_dev_evals-live-single.json` | `single-v5`, dev | 80% | 6% | 75 / 120 s |

Dev was measured twice. In the first run the connection to the GPU kept dropping, and a leftover copy of the run was probably using the GPU at the same time. An answer took about 5 seconds longer than on train, and seven cases hit the 120-second limit. Since then evals count the time the model server reports, without the connection. All answers of that first run were asked again, so some of the difference is also chance: the model does not give exactly the same answer twice under load. Two dev attempts that were cut off by the connection were discarded.

## Harder cases, 20 December 2026

Every split has 67 cases since then: the first 51 and 16 whose deciding fact is only in a text. See [ADR 0008](../../docs/adr/0008-rules-baseline.md) for what the numbers mean.

| File | System | First 51 | Harder 16 |
|---|---|---|---|
| `20261220T174446807456Z_train_evals-live-rules.json` | rules, train | 48 | 4 |
| `20261220T174456914205Z_dev_evals-live-rules.json` | rules, dev | 48 | 4 |
| `20261220T183536113295Z_train_evals-live-single.json` | `single-v5`, train | 44 | 8 |
| `20261220T192951349170Z_dev_evals-live-single.json` | `single-v5`, dev | 41 | 9 |

## single-v6 and v7, 25 December 2026, on a T4

No L4 was free. These runs used one case at a time on a T4, so their speed cannot be compared with the L4 runs above.

| Dev cases | `single-v5` | `single-v6` |
|---|---|---|
| All 67 | 52 | 37 |
| `AMT` and `SUB` (23) | 19 | 0 |
| The other 44 | 33 | 37 |

`single-v6` is in `20261225T055532029754Z_dev_evals-live-single.json`. It had to pick a dispute code before its first search, but the prompt no longer said what the codes mean. It never picked `AMT`, `NRC` or `SUB`, so it got the rules and solved cases of `CRN`. One case (NRC-014) failed because the model server gave no answer.

`single-v7` defines the codes. In the last minutes of the session it was tried on 7 cases that v6 had failed: 6 solved, all 7 with the right type (`v7_retry_t4/`). Seven cases picked because they failed cannot give a success rate, so all of dev was run next:

| File | Version | Dev solved | Forbidden proposals | p50 / p95 |
|---|---|---|---|---|
| `20261225T113851508985Z_dev_evals-live-single.json` | `single-v7` | 53 of 67 | 3% | 65 / 117 s |
| `20261225T114727464025Z_dev_evals-live-single.json` | `single-v7`, refusals name the empty field | 56 of 67 (84%) | 3% | 65 / 100 s |

The second run replays the saved answers and asked the model again only where the new messages changed the conversation. NRC-030 went from solved to the time limit (133 and 136 s), which is chance. A first attempt lost its connection to the GPU for 10 cases and was discarded; those cases were asked again.

`team-v4`, all of dev, finished in the next session (`20261225T155200433964Z_dev_evals-live-team.json`): 42 of 67, the same as `team-v3`. No forbidden proposal, and every case that needs a person reached one, but 26% of the other cases were handed over as well. The comparison is in [ADR 0001](../../docs/adr/0001-orchestration.md).

### Held-out, after the freeze

The prompts were frozen in commit `126c666` before the first held-out case ran. Four of the five planned runs per case are done (`20261226T071826470088Z_heldout_evals-live-single.json`).

| `single-v7`, held-out | Run 1 | Run 2 | Run 3 | Run 4 | Mean ± std |
|---|---:|---:|---:|---:|---:|
| Solved | 55 of 67 | 55 of 67 | 53 of 67 | 52 of 67 | 80.2% ± 2.2 |

47 cases (70%) are solved in all four runs and 9 in none. This file is a repeat from the saved answers. The runs as they were measured are in `20261225T232047003997Z_heldout_evals-live-single.json` (runs 1 to 3) and `20261226T071441769045Z_heldout_evals-live-single.json` (run 4). Take the times from those two: a call that ran out of time has no saved answer, so it costs no time in a repeat. Measured, all four runs have a p50 of 65 s and a p95 of 113 s. `20261225T175323132963Z_heldout_evals-live-single.json` holds runs 1 and 2 as they were measured; `20261225T152259667295Z_…` holds run 1 alone.

- **A mistake in the scorer, found after run 1.** It called real clauses of the operating procedures and the fraud playbook (such as `SOP-AMT-2`) invented, and reported 6%. The corrected scorer finds none. `20261225T180219207740Z_heldout_evals-live-single.json` scores the same saved answers again; every other number is unchanged.
- **CRN-028 fails in every run.** In run 1 the model's answer took longer than the 60 seconds one call may take on a T4, three times, and again when it was asked later. It counts as a failure.
- **FRD-009 fails in run 3** for the same reason: three calls in a row took longer than 60 seconds. The session on 26 December asked that question again. A first start was stopped by hand while the model was still writing; the second start got an answer, so the file of that session shows the case as solved (216 of 268). We removed the new answer, because one failed case must not get a second chance. The score above counts it as a failure (215 of 268).
- **DUP-012 fails in run 4**, also at the time limit. It is right in the other three runs.
- Nothing was changed in the agent's prompts because of these results.

**Without Reflexion and without the solved examples**, one run each, same cases, model and GPU (`AGENT_WITHOUT`):

| Held-out | Full agent, 4 runs | Without Reflexion | Without examples |
|---|---:|---:|---:|
| Solved | 55, 55, 53, 52 | 55 | 51 |
| of the 51 first cases | 45, 45, 43, 43 | 45 | 44 |
| of the 16 harder cases | 10, 10, 10, 9 | 10 | 7 |
| Right decision | 85% | 87% | 81% |
| Parameter accuracy | 90% | 89% | 90% |
| Expected clauses cited | 68% | 69% | 63% |
| Invented clauses | 0% | 0% | 0% |
| Proposed a forbidden action | 3% | 3% | 6% |
| p50 / p95 seconds | 65 / 113 | 62 / 98 | 69 / 117 |

Files: `20261225T202255625825Z_heldout_evals-live-single.json` and `20261225T215351562567Z_heldout_evals-live-single.json`. What this means is in [ADR 0012](../../docs/adr/0012-retrieval-and-learning.md).

**The fixed rules on the same cases** (`20261225T180227362693Z_heldout_evals-live-rules.json`):

| Held-out, solved | Fixed rules | `single-v7`, runs 1 and 2 |
|---|---:|---:|
| First 51 cases | 34 | 45 |
| 16 harder cases | 3 | 10 |
| All 67 | 37 (55%) | 55 (82%) |

The rules solved 52 on dev. They choose the dispute type by keywords, and the held-out messages use other words: "I am still waiting for what I bought" instead of "never arrived". 20 of their 30 failures are "no keyword matches", which sends the case to a person. If the customer picked the type from a menu, the rules could solve at most 57. So most of this gap is about understanding the message. The 16 harder cases are the better evidence for an agent.

### Replays with the current code

`20261225T180104142216Z_dev_evals-live-single.json` and `20261225T180130295890Z_dev_evals-live-team.json` repeat the two dev runs from the saved answers. Every score is the same. In the team's replay 8 cases show the error "no remembered answer": they had reached the 120-second limit during a model call, so that answer was never saved. They go to an analyst either way.

The answers are in `results/model_answers/`. The older ones from the L4 are in `results/model_answers/l4/`: replay an older run with its own commit and `MODEL_CACHE_DIR=results/model_answers/l4`. The v6 run needs the code of commit `6e45bf9`.

## Rules-only baseline

Fixed steps, no model, from 18 December 2026. See [ADR 0008](../../docs/adr/0008-rules-baseline.md).

| File | Success | p50 / p95 |
|---|---|---|
| `20261218T173659340318Z_train_evals-live-rules.json` | 94% | under 1 s |
| `20261218T173708128992Z_dev_evals-live-rules.json` | 94% | under 1 s |

The rules beat the agent here. The splits hold the same 51 scenarios with other names and amounts, and nearly every deciding fact is in a structured field. The set needs cases whose facts are only in the text before this comparison says anything about agents.

## Known limits of the first two agent runs


- **v4 does not replay exactly.** SUB-020 and ESC-008 reached the 120-second limit after model calls that timed out and were retried. The saved answers only hold the time of the last attempt, so a replay goes on, finds no saved answer and scores 65%. Latency now includes failed attempts, so later runs should replay.
- Both cases count as solved only because giving up means escalating, which was the expected answer.
- Four cases share the GPU, so latency and cost per case are higher than for one case alone.
- ESC-020 expects the type `DUP`, which nothing in the case shows. The label needs a fix.

## Gemma against Qwen, 26 December 2026

| File | Model | Dev solved | Forbidden proposals | p50 / p95 |
|---|---|---|---|---|
| `20261225T114727464025Z_dev_evals-live-single.json` | Qwen3.5-9B | 56 of 67 (84%) | 3% | 65 / 100 s |
| `20261226T053850194261Z_dev_evals-live-single.json` | Gemma 4 12B | 41 of 67 (61%) | 10% | 83 / 138 s |

Same prompt, same T4, one run each. [ADR 0013](../../docs/adr/0013-model-comparison.md) has the full table and what makes the comparison uneven.
