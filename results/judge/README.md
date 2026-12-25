# The LLM judge

gpt-oss-20b reads an explanation, the case file and the policy, and answers the two questions the human raters answered: is every fact true, and does the explanation support the decision? Reproduce from the saved answers: `make judge-validate ROUND=1`, `ROUND=2`, and `make judge-score RESULTS=<eval run>`.

## Is it as good as a person?

The judge was adjusted on round one only (40 explanations rated by P5). Three versions were tried there, and the first was the best (`prompts/CHANGELOG.md`). It then judged round two **once**: the same 40 explanations, rated by P1 and P5 with the correct answer beside each one.

| Cohen's kappa, round two | Policy | Facts |
|---|---:|---:|
| P1 and P5 with each other | 0.61 | 0.40 |
| Judge and P1 | 0.47 | -0.06 |
| Judge and P5 | 0.53 | 0.33 |
| **Judge and the answers P1 and P5 share** | **0.64** (34 items) | **-0.04** (35 items) |
| The same, plain agreement | 88% | 91% |

- **Policy: usable.** It passes our limit of 0.6 against the shared answers. Those leave out the 6 explanations on which the raters disagreed, which are probably the hardest. Against each rater alone it stays below 0.6.
- **Facts: not usable.** Nearly every answer is "yes", so plain agreement looks good and kappa shows that the judge does not find the same wrong facts as people do. The raters do not agree well on this question either. We do not report the judge's facts number as a quality measure. Invented clauses and wrong amounts are checked by code instead.
- 40 explanations are few: one different answer moves kappa by several hundredths.

## The held-out explanations

`20261225T163027432498Z_score.json` judges the 67 explanations of held-out run 1. The judge says 55 (82%) support the right decision for a right reason. It agrees with the scorer on 59 of 67 cases: 51 solved and accepted, 8 failed and rejected.
