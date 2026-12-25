# RCA 3. The three-agent team sent solvable cases to an analyst

20 December 2026. Investigator, auditor and executor, `team-v1` to `team-v3`, Qwen3.5-9B.

## Symptom

The first version of the team solved 18 of 67 training cases. It escalated 79% of the cases that it should have solved itself. No failed case ended in a wrong payment proposal: 45 were escalated, and 4 got a wrong decision without a payment.

## Evidence

Each run record holds the reason for its escalation. One run per case on the same 67 training cases:

| Why the case failed | [v1](../../results/eval/20261220T185444290261Z_train_evals-live-team.json) | [v2](../../results/eval/20261220T192114450232Z_train_evals-live-team.json) | [v3](../../results/eval/20261220T195131401185Z_train_evals-live-team.json) |
|---|---:|---:|---:|
| A good document reported as suspicious, with the problem "None" | 19 | 0 | 0 |
| Auditor's rounds used up: no payment amount | 18 | 0 | 0 |
| Auditor's rounds used up: clause outside its sections | 5 | 0 | 0 |
| A limit reached: repeated lookup, 12 lookups, 120 seconds or 2 returns | 2 | 12 | 10 |
| Everything else, mostly a wrong decision | 5 | 14 | 12 |
| **Solved** | **18** | **41** | **45** |

## Root cause

**The formats between the agents allowed answers that code then had to reject.**

- The document problem was free text. The investigator wrote the word "None" for a good document, and code took any text for a problem.
- The auditor's amount was an optional field. A small model skips optional fields, so each retry failed in the same way until the rounds ran out.
- The answer format allowed any clause ID, although the auditor saw only some sections.

Fixing these let more cases reach the later steps, where the second cause showed: **the investigator wasted its lookups.** It looked up transactions one at a time, or repeated a lookup, until a limit stopped it.

## Fix

- **v2:** document problems come from a fixed list. Every field of the verdict is required, the reasons come before the decision, and only clauses that were shown can be cited.
- **v3:** the investigator is told to look up everything about the merchant at once. The auditor sees the customer's other charges at that merchant, and code questions an amount that differs from the calculation.

The limits themselves were not raised. They did their job: every one of these cases reached a person with its context.

## Result

| Train, 67 cases | v1 | v2 | v3 |
|---|---:|---:|---:|
| Success | 26.9% | 61.2% | 67.2% |
| Unnecessary escalations | 78.9% | 28.1% | 19.3% |
| Cases that should go to a person and did | 100% | 90% | 90% |

On the dev cases, which were not used for these fixes, v3 solved [41 of 67](../../results/eval/20261220T211911056888Z_dev_evals-live-team.json) (61.2%).

## What is left

- Limits still end 10 of the 22 failed training cases in v3, and 12 of the 26 on dev.
- One training case and one dev case that needed a person got a refund proposal in v2 and v3. The input guard of 22 December now escalates both kinds.
- The single agent solves more cases, so it stays the default ([experiment](../experiments/shadow_team_vs_single.md)).
