# Human test results

`summary.json` is written by `uv run python -m scripts.human.score` from the files in this folder.

P5 is the project's owner, and had seen no case before solving page 1. The other participants are not involved in the project.

**Page 1, disputes by hand:** P1, P2 and P5, 20 disputes each. P1 told the organiser that they used no AI assistant here. We asked because of their page 3 answers, and we cannot verify it. The share solved is 60% with or without P1. It is also 60% without P5, and the median time is then 2.29 minutes instead of 2.33.

**Page 3, rating explanations:** one valid rater, P5, so there is no agreement score. `excluded/ratings_P1.json` is left out. The page forbids AI assistants, and eight of P1's notes look written by one: they are long and polished, unlike the later ones, and one describes another case. With that file included, kappa was 0.41 for facts and 0.13 for policy, below our target of 0.6. P5 also rated 11 of the 40 explanations in under 20 seconds.

**Page 4, rating explanations, round two:** waiting for P1 and P5.

**Page 2, workbench:** one session so far, P3, on 20 December.

- The form was filled in after all five cases were closed, in the order of the list on the screen and not of the form. `original/workbench_P3.json` is the file as we got it. In `workbench_P3.json` only the case codes were corrected. The organiser told us the order, and the amounts P3 wrote down match it.
- Decisions and times come from the bank's audit log (`workbench_logs/P3.json`), not from the form. The seconds in P3's form only measure filling it in, so they are not used. The time of P3's first case, the fraud, is unknown.
- A case lasts from the end of the previous one until it is closed, so the minutes include thinking aloud and breaks.
- P3 controlled the organiser's PC through a shared screen. The delay adds time that we did not measure.
- P3 worked from the last case to the first, so the tasks were not seen in the planned order.
- After this session the form was changed: it names the customer and asks for the answers after every case. The tasks are the same.
- P3 did not see the line about the filing date that the workbench shows since 20 December (see page 5).

**Page 5, P5 against the clock:** done on 20 December. It does not show whether the workbench saves time.

- By the clock, the five cases took 8.05 minutes with the workbench and 12.0 by hand, 33% less. **We do not use this number.** The clock shows 154 seconds for the first case, but the audit log has 170 seconds between P5's first and last step in it. We do not know why. The page drops time if the browser pauses its tab for over a minute, and the clock may also have been stopped early.
- The whole session took 31.3 minutes, with the untimed questions and any breaks. The true time lies somewhere between.
- Against the answer key P5 solved 2 of 5 with the workbench and 3 of 5 by hand. Only two of the five pairs are a fair comparison, and P5 solved both of them both ways:
  - In the fraud and the subscription case the key is "escalate", but the agent had already escalated them to P5. P5 then froze the card and filed a chargeback, which follows DHP-7.1 and DHP-7.3. For the subscription, the policy leaves the decision to the analyst.
  - The promised refund was one day too early on the filing date. Page 1 says to treat that date as today and the workbench did not, so on the real date the refund would be right.
- We decided which pairs are fair after seeing the answers. `summary.json` has both counts.
- In the promised refund case the agent was wrong: it said that the 14 days had passed when it was day 13. P5 approved its refund. A person did not catch a mistake in counting days, so code should check it.
