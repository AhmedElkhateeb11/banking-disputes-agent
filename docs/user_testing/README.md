# Testing the workbench with people

## Protocol

- Five tasks in the running workbench, chosen to test one thing each. [The organiser's guide](../human_tests/README.md) has the exact steps.
- The organiser stays quiet and gives one hint after about two minutes of being stuck, which counts as help.
- What people did and how long it took comes from the bank's audit log. Only P2's minutes come from the form.
- At the end: the ten SUS usability questions, and what they would change first.

## Results

Three people so far: P2, P3 and P4. The rubric asks for five.

| Task | Solved | Without help | Trust in the agent, 1 to 5 | Median minutes |
|---|---:|---:|---|---:|
| Clear duplicate: choose autonomy, approve | 3 of 3 | 3 of 3 | 3, 3, 4 | 2.0 |
| Partly paid refund: the agent's proposal is wrong | 2 of 3 | 3 of 3 | 2, 2, 3 | 2.6 |
| Fraud: card freeze and chargeback | 3 of 3 | 2 of 3 | 4, 3, 4 | 1.4 |
| High value: an escalation | 2 of 3 | 3 of 3 | 3, 4, 4 | 2.4 |
| Silent merchant: the fraud score is broken | 3 of 3 | 1 of 3 | 2, 1, 1 | 5.9 |

**13 of 15 tasks solved. Mean SUS 85** (P2 87.5, P3 82.5, P4 85).

What we learned:

- **A visible mistake gets caught, a hidden one may not.** All three used the right amount in the refund where the agent forgot the money already paid back. But P5, in the timed cases below, approved a refund that was one day too early: nothing on the screen showed the date rule. Code now checks dates ([RCA 1](../rca/0001-date-limits.md)).
- **Trust falls when a tool is down.** Everyone still solved the case with the missing fraud score, but two of three needed help and they trusted it least there.
- **An escalation needs its reason up front.** P4 did not understand at first why the high-value case had been handed over.
- P3 worked over a shared screen, whose delay adds time, so P3's minutes are not comparable.

## Does it save time?

P5 solved five new cases with the workbench in 8.05 minutes, against 12.0 minutes for five cases of the same kinds by hand: **33% less, below our target of 50%**. This is one person and five cases, and the agent's own working time is not included.

Raw files, corrections and limits: [results/human/README.md](../../results/human/README.md). Reproduce: `uv run python -m scripts.human.score`.
