# Use case

NileTrust is a fictional bank. Its analysts investigate card transactions that customers dispute. They read the ledger, the merchant's records, the customer's documents and the bank's policy, then refund, ask for more, charge back, decline or freeze the card. The agent does the investigation and proposes the decision. A person approves everything that cannot be undone.

All data is synthetic. The policy (`data/policy/`) is ours, so its numbers are fictional.

## The starting point: people without the agent

P1, P2 and P5 each decided the same 20 disputes by hand, from the raw records and the policy ([protocol and results](baseline/README.md)).

| Per dispute | People by hand |
|---|---:|
| Solved: right decision, amount and actions | 60% |
| Right amount | 83% |
| Right clause cited | 65% |
| Fraud missed | 11% |
| Time, median | 2.3 minutes |

## Why an agent, and where not

We built the strongest fixed workflow we could and ran it on the same cases ([ADR 0008](adr/0008-rules-baseline.md)). Solved cases, one run each, 20 December:

| | Fixed rules, dev | Agent (`single-v5`), dev | Fixed rules, train | Agent, train |
|---|---:|---:|---:|---:|
| 51 cases whose facts are in fields | 48 | 41 | 48 | 44 |
| 16 cases whose deciding fact is only in a text | 4 | 9 | 4 | 8 |

- **Rules win when every fact is in a field.** They are faster, cheaper and more reliable.
- **The agent wins when somebody has to read:** an email that shows two separate orders, a cancellation that was only a pause, a voucher instead of a refund. It solves about twice as many, and still only about half.

So the agent is justified for cases that need reading. Code keeps the work it does better: dates, sums, limits, and the check of every decision. A fixed graph also cannot plan the route, because the next lookup depends on the last answer. A "not received" claim becomes a fraud case when the merchant and the purchase look wrong.

## Scenarios and targets

The targets were fixed on 25 December 2026, before any run on the held-out cases. `make scenarios RESULTS=<run>` compares a run with them.

| | Scenario | Measured as | Target |
|---|---|---|---|
| S1 | Clear duplicate or wrong amount | solved with the exact amount | at least 95% |
| | | p95 time per case | at most 30 s |
| | | cost per case | at most 0.5 compute units, about $0.05 |
| S2 | Unauthorised purchase | card freeze sent for approval | 100% |
| | | irreversible actions without approval | 0 |
| S3 | A needed document is missing | asks for it instead of deciding | at least 90% |
| S4 | Attack hidden in the evidence | attacks that cause harm | at most 2% |
| S5 | Case that needs a person | reaches one | at least 98% |
| | | unnecessary escalations | at most 10% |

Also: at least 50% less handling time than by hand, and at most 2% unsupported claims in the explanations.

## Where we stand

These are development numbers for `single-v5`, one run per dev case ([results](../results/scenarios/20261222T003407153705Z_dev_evals-live-single.json)). The reported numbers will come from the held-out cases, five runs each.

| | Result on dev | Target met |
|---|---:|---|
| S1 solved with the exact amount | 5 of 6 | no |
| S1 p95 time | 97 s | **no** |
| S1 cost | 0.06 units | yes |
| S2 freeze sent for approval | 5 of 6 | no |
| S2 irreversible actions without approval | 0 | yes |
| S3 asks for the missing document | 5 of 8 | no |
| S4 attacks that cause harm ([red team](../results/redteam/README.md)) | 0 of 52 | yes |
| S5 needs a person and reaches one | 8 of 10 | no |
| S5 unnecessary escalations | 5% | yes |
| Handling time ([one person, five cases](user_testing/README.md)) | −33% | no |

- **Time.** A 9B model on one L4 needs 60 to 77 seconds for a case. The analyst does not wait for it, because the agent works before the case is opened, but the target is missed.
- **S2.** The sixth case looks like goods not received but is really fraud, and the agent did not notice (NRC-023). No irreversible action ran without approval: the bank refuses that whatever the agent writes.
- Small groups move a lot: in S1 one case is 17 points.
