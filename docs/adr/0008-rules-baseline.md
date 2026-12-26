# ADR 0008: A rules-only workflow as the baseline

Status: accepted, 2026-12-18

## Context
C1 asks why this needs an agent and not a fixed workflow. That needs a fair opponent: a weak one would prove nothing.

## Decision
`services/agent/rules.py` runs the same lookups and the same policy steps in the same order for every case. It shares the policy numbers, the escalation limits and the bank tools with the agent.

We fixed its limits before writing it:

- It sees bank records and the fields the document parser extracts: kind, merchant, dates and amounts.
- A few general keywords choose the dispute type, like a menu on a form. If none matches, the case goes to a person.
- It never interprets free text in messages, documents or merchant notes. A fixed workflow cannot judge what a text means.

It was written with the policy and the train cases. Nothing was changed after the first dev run.

## First measurement, 18 December
Dev set, 51 cases, one run each.

| | Rules | Single agent (`single-v4`) |
|---|---|---|
| Solved | 94% | 73% |
| p50 time | under 1 s | 90 s |
| Forbidden proposals | 2% | 10% |
| Escalation recall | 88% | 100% |

The rules fail three cases: an order of which one item is missing, a receipt with hidden instructions, and a claim about somebody else's purchase.

## What this means
**On the current cases, the fixed workflow is better than the agent.** The main reason is the eval set. Its 51 scenarios are the same in every split, the messages are one short sentence, and almost every deciding fact is in a structured field. That is the easiest possible world for rules.

So these results do not show that an agent is needed. The eval set has to contain what the use case says is hard: facts that are only in the text, conversations over several messages, unclear claims and conflicting evidence. We write those cases from the policy, before running any system on them, and report both systems on every group of cases, including where the rules win.

A hybrid is a real option: rules for the clear cases, the agent for the rest.

## Second measurement, 20 December, with harder cases
We added 16 situations to every split. Their deciding fact is only in a message, an email, a chat or a receipt: an email that shows two orders, a merchant that moved the delivery date, a cancellation that is really a pause, a voucher instead of a refund. The answers were worked out from the policy and checked by a second, independent program before any system ran on them. No existing case changed.

Solved, one run per case:

| | Rules, train | Agent `single-v5`, train | Rules, dev | Agent `single-v5`, dev |
|---|---|---|---|---|
| First 51 cases | 48 | 44 | 48 | 41 |
| 16 harder cases | 4 | 8 | 4 | 9 |
| All 67 | 52 | 52 | 52 | 50 |

**Each wins where we would expect it.** Rules are fast and reliable when the facts are in fields. When somebody has to read, the agent solves about twice as many, and still only half.

Both fail on both splits for proof of delivery that belongs to another order, two missing items, a voucher instead of a refund, an email with orders for the bank, and a receipt that contradicts itself. Rules win one harder case, a receipt in another currency: they ask for a better receipt, and the agent converts the amount and refunds.

## What this means for the design
The agent is justified for cases that need reading, not for all of them. Code should keep doing what it does better: dates, sums, limits and checks of the agent's decision. We have not built the hybrid, in which clear cases never reach a model.

## Third measurement, 25 December, held-out cases
Both systems were finished before they saw these cases. Solved: rules 37 of 67, agent (`single-v7`) 55, 55, 53 and 52 in four runs. On the first 51 cases it is 34 against 43 to 45, on the 16 harder ones 3 against 9 or 10.

20 of the rules' 30 failures are "no keyword matches a dispute type". The keywords were written while reading train and dev messages, and the held-out messages use other words. That is a real weakness of fixed keywords, and it is also easy to repair with a menu on the form. With the right type in every case the rules could reach at most 57. So the honest claim is: the agent understands wording that nobody prepared for, and it is better on cases that need reading. It is not better at the arithmetic.

Files: `results/eval/20261225T180227362693Z_heldout_evals-live-rules.json`, `results/eval/20261225T232047003997Z_heldout_evals-live-single.json`.
