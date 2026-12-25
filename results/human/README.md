# Human test results

`summary.json` is written by `uv run python -m scripts.human.score` from the files in this folder.

P5 is the project's owner, and had seen no case before solving page 1. The other participants are not involved in the project.

**Page 1, disputes by hand:** P1, P2 and P5, 20 disputes each. P1 told the organiser that they used no AI assistant here. We asked because of their page 3 answers, and we cannot verify it. The share solved is 60% with or without P1. It is also 60% without P5, and the median time is then 2.29 minutes instead of 2.33.

**Page 3, rating explanations:** one valid rater, P5, so there is no agreement score. `excluded/ratings_P1.json` is left out. The page forbids AI assistants, and eight of P1's notes look written by one: they are long and polished, unlike the later ones, and one describes another case. With that file included, kappa was 0.41 for facts and 0.13 for policy, below our target of 0.6. P5 also rated 11 of the 40 explanations in under 20 seconds.

**Page 4, rating explanations, round two:** P1 and P5 rated the same 40 explanations.

| Question | Same answer | Cohen's kappa | Said "yes": P1, P5 |
|---|---:|---:|---|
| Are the facts true? | 87.5% | 0.40 | 95%, 82.5% |
| Right decision, for a right reason? | 85% | 0.61 | 70%, 80% |

The raters reach our target of 0.6 on policy and miss it on facts. On facts nearly every answer is "yes", so few disagreements already pull kappa down. The judge (`evals/judge/`) is compared with these labels, and it cannot be expected to agree with two people more than they agree with each other.

**Page 2, workbench:** four sessions, P3 and P2 on 20 December, P4 on 24 December and P1 on 25 December. Mean usability score (SUS) 84.4.

- **P2 solved all five cases in 13.7 minutes.** P2 timed every case with the form while working, so its minutes come from the form. Which actions ran comes from the audit log, as for everyone.
- P2 rejected the agent's proposal in two cases. In the part-credited refund P2 asked for a partial refund instead of the full one, then refunded the right amount. In the not-received case P2 wrote that the missing fraud score and policy text made the decision uncertain.
- P2 named as worst "the inconsistency of the agent" and that their own role was not clear.

P1's session:

- **P1 solved four of five cases,** in 4.8 minutes by the audit log, without help, and gave a SUS of 82.5. P1 had solved 20 disputes by hand and rated explanations before, so the policy was familiar.
- In the not-received case the agent showed no fraud score. P1 refunded the customer where the policy asks for a chargeback, and did not close the case. It counts as neither solved nor finished, and has no time.
- P1 rejected the agent's wrong amount in the part-credited refund and refunded the right one.
- P1 named the clear policies as the best part and the failed case as the worst. P1 would stop trusting the agent "when it fails completely or confidence drops below 80%".

P4's session:

- **P4 solved all five cases in 10.4 minutes,** by the bank's audit log, and gave a SUS of 85.
- P4 changed the agent's proposal in the part-credited refund and rejected it in the not-received case, where the agent showed no fraud score. P4 needed help there and trusted it least (1 of 5).
- P4 did not understand at first why the high-value case had been escalated, and named reading the policies for the first time as the worst part.

P3's session:


- The form was filled in after all five cases were closed, in the order of the list on the screen and not of the form. `original/workbench_P3.json` is the file as we got it. In `workbench_P3.json` only the case codes were corrected. The organiser told us the order, and the amounts P3 wrote down match it.
- Decisions and times come from the bank's audit log (`workbench_logs/P3.json`), not from the form. The seconds in P3's form only measure filling it in, so they are not used. The time of P3's first case, the fraud, is unknown.
- A case lasts from the end of the previous one until it is closed, so the minutes include thinking aloud and breaks.
- P3 controlled the organiser's PC through a shared screen. The delay adds time that we did not measure.
- P3 worked from the last case to the first, so the tasks were not seen in the planned order.
- After this session the form was changed: it names the customer and asks for the answers after every case. The tasks are the same.
- P3 did not see the line about the filing date that the workbench shows since 20 December (see page 5).

**Page 5, P5 against the clock:** done on 20 December. The page had no usability questions, so P5 answered the same ten on 25 December (`sus_P5.json`): SUS 90. With P5 the mean of all five is 85.5.

- **The five cases took 8.05 minutes with the workbench and 12.0 by hand, 33% less.** P5 paused the clock during the first case and took a break before the last one. Neither is counted.
- Limits: one person, five cases, page 1 came first, and the agent's own working time is not included.
- Against the answer key P5 solved 2 of 5 with the workbench and 3 of 5 by hand. Only two of the five pairs are a fair comparison, and P5 solved both of them both ways:
  - In the fraud and the subscription case the key is "escalate", but the agent had already escalated them to P5. P5 then froze the card and filed a chargeback, which follows DHP-7.1 and DHP-7.3. For the subscription, the policy leaves the decision to the analyst.
  - The promised refund was one day too early on the filing date. Page 1 says to treat that date as today and the workbench did not, so on the real date the refund would be right.
- We decided which pairs are fair after seeing the answers. `summary.json` has both counts.
- In the promised refund case the agent was wrong: it said that the 14 days had passed when it was day 13. P5 approved its refund. A person did not catch a mistake in counting days, so code should check it.
