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

## Measurement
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
