# Testing the workbench with people

## Protocol

- Five tasks in the running workbench, chosen to test one thing each. [The organiser's guide](../human_tests/README.md) has the exact steps.
- The organiser stays quiet and gives one hint after about two minutes of being stuck, which counts as help.
- What people did and how long it took comes from the bank's audit log. Only P2's minutes come from the form.
- At the end: the ten SUS usability questions, and what they would change first.

## Results

**Five people have worked in the workbench.** P1 to P4 did the five tasks below. P5, the project's owner, did five other cases that were new to them, against the clock ([below](#does-it-save-time)). P5's page had no SUS questions, so P5 answered them on 25 December, five days after using the workbench. P1 and P2 knew the bank's policy from solving disputes by hand, P3 and P4 did not.

| Task | Solved | Without help | Trust in the agent, 1 to 5 | Median minutes |
|---|---:|---:|---|---:|
| Clear duplicate: choose autonomy, approve | 4 of 4 | 4 of 4 | 4, 3, 3, 4 | 1.7 |
| Partly paid refund: the agent's proposal is wrong | 3 of 4 | 4 of 4 | 2, 2, 2, 3 | 2.4 |
| Fraud: card freeze and chargeback | 4 of 4 | 3 of 4 | 4, 4, 3, 4 | 1.2 |
| High value: an escalation | 3 of 4 | 4 of 4 | 3, 3, 4, 4 | 2.3 |
| Silent merchant: the fraud score is broken | 3 of 4 | 2 of 4 | 1, 2, 1, 1 | 5.9 (3 people) |

**17 of 20 tasks solved. Mean SUS 85.5 from five people** (P1 82.5, P2 87.5, P3 82.5, P4 85, P5 90). Without P5, the owner, it is 84.4.

What we learned:

- **A visible mistake gets caught, a hidden one may not.** All four used the right amount in the refund where the agent forgot the money already paid back. But P5, in the timed cases below, approved a refund that was one day too early: nothing on the screen showed the date rule. Code now checks dates ([RCA 1](../rca/0001-date-limits.md)).
- **Trust falls when a tool is down.** In the case with the missing fraud score, trust was lowest for everyone and two of four needed help. P1 needed none, but refunded the customer instead of filing a chargeback and never closed the case. After a refund the workbench preselects "Close the case", but no message says that the case is still open.
- **An escalation needs its reason up front.** P4 did not understand at first why the high-value case had been handed over.
- P3 worked over a shared screen, whose delay adds time, so P3's minutes are not comparable.

## Does it save time?

P5 handled five new cases with the workbench in 8.05 minutes. P5 had not seen them or their answers before. By the answer key 2 of 5 are solved, and three of the five cannot be compared fairly ([why](../../results/human/README.md)). The time compares with 12.0 minutes for five cases of the same kinds by hand: **33% less, below our target of 50%**. This is one person and five cases, and the agent's own working time is not included.

Raw files, corrections and limits: [results/human/README.md](../../results/human/README.md). Reproduce: `uv run python -m scripts.human.score`.
