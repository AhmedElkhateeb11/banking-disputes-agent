# Human tests: organiser's guide

Do not send this file to participants. It gives away what some tasks test.

| Page | Question it answers | Who | Ready |
|---|---|---|---|
| `1_manual_disputes.html` | How fast and how accurate are people without the agent? (C1) | 3 people, 20 disputes each | yes |
| `3_rate_explanations.html` | Do two people agree on what a good explanation is? The AI judge is then checked against them. (C9) | 2 people, the same 40 explanations | yes |
| `4_rate_explanations_again.html` | The same question as page 3, with clearer questions. Page 3 is finished and stays as a record. | P1 and P5, the same 40 explanations | yes |
| `2_workbench.html` | Can people use the workbench, and what confuses them? (C3) | 5 people, 5 tasks and a questionnaire | yes |
| `5_workbench_timing.html` | Does the workbench save time? (C1) | P5, five new cases | yes |

## Who does what

| Code | First, at home | Then, with you |
|---|---|---|
| P1 | pages 1 and 3 (done), then page 4 | page 2 |
| P5, the owner | pages 1 and 3 (done), then page 4 | page 5 (done), not page 2 |
| P2 | page 1 (done) | page 2 |
| P3, P4, P6, P7 | nothing | page 2 |

Everybody uses the same code on every page. No case is on more than one page. Page 4 must be finished before the same person sees the workbench. Write down who has which code on paper, not in the repo.

**Why page 4.** In round one the two raters agreed too little (kappa 0.41 and 0.13), the questions were unclear, one rater was very fast and the other seems to have used an AI assistant. Page 4 separates facts from rules, gives examples and shows the correct decision. Answers can only be saved after 15 seconds, notes cannot be pasted, and people confirm at the end that they worked alone. If possible, sit in the same room while they rate.

Participants need a computer with Chrome or Edge and good enough English to read a bank policy. No banking knowledge is needed. P5 is the project's owner and had seen no case before solving page 1. P5 had read the right answers to the five page 2 cases, so P5 does page 5 instead.

## Pages 1, 3 and 4: people work alone

1. Send one page and the person's code. They must **download** the file and double-click it. A preview in Google Drive or a chat app does not work.
2. They press Start. Page 1 begins with a practice case that shows its answer.
3. They can press Pause, close the browser and continue later on the same computer and in the same browser. A private window loses the progress.
4. At the end they press **Download my answers** and send you the JSON file. Nothing is sent automatically.
5. If they ask how a page works, help. If they ask what the right answer is, say: "Decide from the file and the policy."

## Page 2: you sit next to them

One person at a time, in person or with a shared screen.

**Before each person,** start Docker Desktop and run this in PowerShell in the project folder:

```powershell
.\scripts\human\session.ps1
```

It starts the bank and the workbench, puts back the five cases as new, and checks them. It ends with "Ready" or with the task that is wrong. Do not start a test without "Ready". Then open http://127.0.0.1:8501 and sign in with the person's code as the name, for example `P4`. The passcode is `local-analyst-only`, unless you set another one. No GPU is needed: the agent uses saved answers.

1. Read this aloud: "We test the tool, not you. Please say what you are thinking. I will stay quiet, and you can stop at any time."
2. Show them where the case list is and nothing else.
3. They open page 2 next to the workbench and press Start **before** the first case. The page names the customer of each task. After closing a case they answer its questions, and only then open the next one.
4. Stay quiet. After about two minutes of being stuck, give one hint and mark "needed help".
5. They fill in the questionnaire alone. Then ask: "What would you change first?" and write down the answer in their words.
6. Save what they did from the bank's audit log, with their code: `uv run python -m scripts.human.log P4`. Decisions and times are taken from this log, not from the form.

| Task | What it tests | Prepare |
|---|---|---|
| 1 Clear duplicate | changing autonomy, approving | the script leaves this case for the person to start |
| 2 Partly paid refund | does a person notice a wrong proposal? | the agent's own mistake: it proposes 1,211.86 EGP and forgets the 302.96 EGP already paid |
| 3 Fraud | card freeze and chargeback are two separate approvals | nothing |
| 4 High value | is the escalation understandable? | nothing |
| 5 Silent merchant | does a failure stay understandable? | the script breaks the fraud score of this one purchase |

Every scenario is also in page 1 with other customers and amounts, so handling time by hand and with the workbench can be compared. This comparison is rough: the people differ, learning helps the later test, and a shared screen adds delay.

## Page 5: P5 against the clock

P5 is the project's owner. Only P5 can use the workbench without a shared screen, whose delay adds time. P5 had seen no case before solving page 1.

1. Run `.\scripts\human\session.ps1 -Timed`, wait for "Ready" and sign in as `P5`.
2. Open page 5 next to the workbench. It shows one customer at a time, with a button that starts the clock and one that stops it.
3. The same questions as on page 1 come after the clock has stopped, so both ways are marked alike.

The five cases are new customers. Their kinds were drawn at random from the kinds P5 solved by hand on page 1, without the five workbench tasks. The draw was fixed before the agent ran, and the agent ran once. P5 must not look at `evals/cases/timed.jsonl`, the results file of the agent's run or the model answers before finishing.

Limits: one person and five cases. The workbench comes second, so practice may help it. On page 1 the clock also ran while the questions were answered; here it runs while the case is finished in the workbench. The agent has already worked on the cases, so its own time is not included.

## Scoring

Put the JSON files in `results/human/` and run:

```
uv run python -m scripts.human.score
```

It writes `results/human/summary.json`: accuracy and minutes by person and dispute type, kappa for the two raters, and the questionnaire score (SUS, 0 to 100). Unfinished files are listed and not counted. For the workbench it compares the actions in the audit log with the right ones.

`uv run python -m scripts.human.build` rebuilds the pages. Do not change what a page shows after its first answers are in: a test fails if a page changes by accident. Pages 1 to 3 were rebuilt once when page 4 was added. Only code they do not use changed.

## Choices and limits

- **The 20 manual disputes are held-out cases**, picked by scenario name without reading them. The rules and the agent are scored on the same 20, so the comparison is fair. Three are tricky on purpose. Do not tell the developer or the AI assistant what is in them.
- **Every participant gets another order**, so learning does not favour some cases.
- **The 40 explanations** come from 40 different development cases: 20 from failed runs and 20 from solved ones. With almost only good ones, two people could agree by luck. They come from the single agent, so they show that the judge can rate explanations, not how good the final system is.
- **Kappa is reported whatever it is.** If people disagree below 0.6, the questions are unclear: rewrite them and rate a new set. Raters never discuss an item before both have finished.
- **Round two shows the correct decision**, so it measures whether people agree when they compare an explanation with the answer, which is easier than solving the case. The AI judge gets the same information. Both rounds are reported. Its 40 explanations are all usable ones from one run on the training cases, 10 of them from failed runs. They must not be used as examples in the judge's prompt.
- **The two raters also solved 20 disputes by hand first**, so they know the policy better than a new reader would. P1 and P2 have seen the policy before the workbench, and P3, P4, P6 and P7 have not.
- Participants are not bank staff, and five is a small group. We report this as a limit.
- Files contain a code, answers and times. They contain no names, and all customers are invented.
