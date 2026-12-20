# RCA 1. The agent compared dates with limits by itself

20 December 2026. Single agent, `single-v4`, Qwen3.5-9B.

## Symptom

In the timed case CRN-025 the customer filed 13 days after a promised refund. The policy has a 14-day wait (DHP-6.2). The agent wrote that the wait was over and proposed the full refund, and the analyst approved it.

## Evidence

- CRN-025: [timed run](../../results/eval/20261220T025052965339Z_timed_evals-live-single.json). Every run record holds the tool calls and the rationale.
- The same kind of mistake is behind 12 of v4's 32 failures on the [training](../../results/eval/20261219T235251417159Z_train_evals-live-single.json) and [dev](../../results/eval/20261218T173220209607Z_dev_evals-live-single.json) cases:

| Limit | Cases |
|---|---|
| 60 days to file, or 24 hours between duplicates | DUP-011, DUP-016, DUP-022, DUP-023 |
| 10 days for the merchant to reply | NRC-011, NRC-013, NRC-014, NRC-019, CRN-019, CRN-020 |
| Cancellation date against charge date | SUB-011, SUB-019 |

DUP-016 was filed 70 days after the charge. The rationale says "Filing within 60-day window".

## Root cause

The tools gave the model dates, and the prompt gave it limits. The subtraction and the comparison were left to the model. A 9B model often states such a result without working it out, and nothing checked it: the code verified amounts, owners and clauses, but no dates. The approval step did not help either, because the analyst saw a confident sentence.

## Fix

- `services/agent/deadlines.py` compares every date with the policy values and returns finished sentences, such as "due on 2026-11-27, 13 days before filing; the wait is 14 days".
- `work_out` returns them to the model with the sums.
- Code refuses a decision or an action that the dates rule out, whatever the model writes.
- Prompt `single-v5` no longer explains deadlines.

`tests/test_deadlines.py` holds day 13 and day 14, and the same edges for the other limits.

## Result

One run per case, 51 cases per split.

| | Train v4 | Train v5 | Dev v4 | Dev v5 |
|---|---|---|---|---|
| Success | 65% | 86% | 73% | 80% |
| Forbidden proposals | 16% | 2% | 10% | 6% |
| Cases that should go to a person and did | 75% | 88% | 100% | 75% |
| p50 / p95 | 93 / 127 s | 74 / 134 s | 90 / 130 s | 75 / 120 s |

All 12 cases in the table above are solved now. CRN-025 itself was not run again; day 13 is covered by a test.

## What is left

- On dev, SUB-020 and ESC-017 were escalated by v4 and refunded by v5. SUB-020 has two cancellation dates that conflict. ESC-017 is a receipt with orders for the bank, and the agent wrote that it ignored them instead of escalating. ESC-016 on train fails the same way. That is the next thing to fix.
- Five cases changed for the worse in total: DUP-026, NRC-020, SUB-020 and ESC-017 on dev, FRD-004 on train. DUP-026 and FRD-004 ran out of time.
