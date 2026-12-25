# Baseline: how good are people and fixed rules?

## People by hand

- **Who:** P1, P2 and P5. P5 is the project's owner and had seen none of the cases before. Nobody is a bank analyst, so a trained team would probably be faster and more accurate.
- **What:** 20 synthetic disputes each, the same for everyone, with ledger, merchant records, documents and policy on one page (`docs/human_tests/1_manual_disputes.html`). A practice case with its answer came first.
- **How it is marked:** by the same answer key and the same rules as the agent. The page measures the time per dispute.

| | Solved | Right amount | Right clause | Fraud missed | Median minutes |
|---|---:|---:|---:|---:|---:|
| P1 | 60% | 70% | 45% | 33% | 1.5 |
| P2 | 60% | 80% | 70% | 0% | 3.4 |
| P5 | 60% | 100% | 80% | 0% | 2.5 |
| **All 60 answers** | **60%** | **83%** | **65%** | **11%** | **2.3** |

By type, people solved 78% of the `NRC` and `SUB` disputes, 56% of `FRD` and `CRN`, 53% of `DUP` and 44% of `AMT`.

Three people and 60 answers are a small sample. Notes on each person's answers are in [results/human/README.md](../../results/human/README.md).

Reproduce: `uv run python -m scripts.human.score` writes `results/human/summary.json`.

## Fixed rules

`services/agent/rules.py` runs the same lookups and policy steps in the same order for every case. It solved 52 of 67 dev cases on 20 December. [ADR 0008](../adr/0008-rules-baseline.md) explains how we kept it a fair opponent.

Reproduce: `uv run python -m evals.run --split dev --agent evals.live:rules`, with the bank running as in the main README.
