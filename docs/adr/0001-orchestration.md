# 0001. Route disputes in code

Accepted on 2026-12-20

## Context

We need to compare a single agent and a team on the same disputes. A case may involve untrusted documents, a policy deadline and an action that needs approval. A service restart can happen between a bank write and its checkpoint.

## Options

One agent can keep the whole conversation and policy together. A model supervisor could delegate work, but it would also need access to private context and could choose the wrong role. A code router can constrain each handoff and enforce the same limits on every case.

## Decision

Keep the single agent as the default. In team mode, a LangGraph graph passes validated JSON between an investigator, a tool-free auditor and an executor. Code checks the evidence, calculates deadlines and amounts, validates decisions and limits actions to the approved parameters. Only the router can escalate. The bank still controls approval.

The service checkpoints synchronously in a separate Postgres schema keyed by bank case ID. Team writes have stable identifiers so a retry can recover the original result. Evaluations use a fresh in-memory saver per run.

## Measurement

Both systems ran Qwen3.5-9B on the same 67 train and 67 dev cases, one run per case, four cases at a time on one L4. The held-out cases were not used.

| | Train, single | Train, team | Dev, single | Dev, team |
|---|---|---|---|---|
| Solved | 52 (78%) | 45 (67%) | 50 (75%) | 41 (61%) |
| First 51 cases | 44 | 36 | 41 | 33 |
| Harder 16 cases | 8 | 9 | 9 | 8 |
| Right decision | 82% | 73% | 82% | 66% |
| Cases with a forbidden action | 5 | 2 | 6 | 2 |
| Escalation recall | 70% | 90% | 60% | 90% |
| Escalation precision | 70% | 45% | 67% | 41% |
| Unnecessary escalations | 5% | 19% | 5% | 23% |
| Stopped by a step, loop or time limit | 0 | 10 | 1 | 12 |
| Clause recall | 64% | 49% | 69% | 44% |
| Latency p50 / p95, s | 74 / 135 | 64 / 120 | 77 / 120 | 61 / 120 |
| Input tokens per case, median | 93,782 | 26,234 | 97,660 | 23,439 |
| Compute units per case, mean | 0.059 | 0.050 | 0.058 | 0.049 |

Result files in `results/eval/`:
- single: `20261220T183536113295Z_train_evals-live-single.json`, `20261220T192951349170Z_dev_evals-live-single.json`;
- team: `20261220T195131401185Z_train_evals-live-team.json`, `20261220T211911056888Z_dev_evals-live-team.json`.

The single-agent runs replayed most model answers from earlier runs, so their latency is the recorded time of those answers.

Prompt versions: single-v5 and team-v3 (investigator v3, auditor v3, executor v1). The team went from 18 to 41 to 45 solved train cases across v1 to v3.

## Findings

- The single agent solves more cases on both splits, by 7 on train and 9 on dev.
- The team is safer. It proposed a forbidden action in 4 cases across both splits, against 11 for the single agent, and none on the first 51 cases. It caught 9 of 10 cases that should be escalated on both splits. That includes the injected and split-payment cases ESC-016, ESC-025 and DUP-032, which the single agent misses.
- Most team losses are escalations, not wrong actions. 22 of its cases stopped at a step, loop or time limit and were escalated. Others are missed duplicates when a merchant record says "one order on file" (DUP-002, DUP-014, DUP-020), and too-large amounts on partial deliveries and refunds (NRC-020, NRC-033, CRN-014).
- The team reads about a quarter of the input tokens, because each role sees only its own context. It is faster at the median and cheaper per case.

## Measured again with policy search, Reflexion and examples

25 December 2026, 67 dev cases, one run each, one case at a time on a T4. Speed cannot be compared with the table above.

| Dev | `single-v7` | `team-v4` |
|---|---:|---:|
| Solved | 56 (84%) | 42 (63%) |
| First 51 cases / harder 16 | 44 / 12 | 32 / 10 |
| Right decision | 88% | 67% |
| Cases with a forbidden action | 2 | 0 |
| Escalation recall / precision | 90% / 75% | 100% / 40% |
| Unnecessary escalations | 5% | 26% |
| Clause recall | 71% | 48% |
| p50 / p95, s | 65 / 100 | 66 / 120 |
| Input tokens per case, median | 58,119 | 25,825 |
| Compute units per case, mean | 0.024 | 0.025 |

The gap grew from 9 to 14 cases. 19 cases are solved only by the single agent, 5 only by the team. The new parts helped the single agent and did not help the team, whose cases still end at the time or tool limit. 8 of the team's cases reached the 120-second limit on this slow GPU and went to an analyst. Even if a faster GPU solved all 8, the team would reach 50, still below 56. The team remains the safer of the two: no forbidden action, and no case missed that needs a person.

Files: `20261225T114727464025Z_dev_evals-live-single.json`, `20261225T155200433964Z_dev_evals-live-team.json`.

## Consequences

The single agent stays the default (`AGENT_MODE=single`), because it solves more cases. The team stays available as `AGENT_MODE=team`, and the measurements above are the C8 ablation.

The team's errors are the safe kind: it escalates instead of paying wrongly. That makes it the better candidate once its limits stop cutting cases short. The next changes target the loop guard and the investigator's tool limit, then the "one order on file" reading. Each change will be re-measured on train and dev with the same harness.

The executor sees only a decision and the card it applies to. A restart can repeat an unfinished node, so its inputs must remain replayable.
