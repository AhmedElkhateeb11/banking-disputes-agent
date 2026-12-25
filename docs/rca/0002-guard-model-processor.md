# RCA 2. The injection classifier called every customer an attacker on some processors

25 December 2026. Input guard, Wolf Defender Edge v2.2, standard int8 file.

## Symptom

The CI eval gate failed, passed twice, then failed on main with the same code. In both failures the single agent and the team solved 6.0% of the dev cases instead of 77.6% and 62.7%, with identical numbers. All 67 cases went to an analyst and the model was never asked.

## Evidence

- Failed runs: [51683121521](https://github.com/AhmedElkhateeb11/banking-disputes-agent/actions/runs/51683121521) and [51689356041](https://github.com/AhmedElkhateeb11/banking-disputes-agent/actions/runs/51689356041). The first kept no records, so we made the job save them. The second then showed the reason in every case: "Customer message 1 contains instructions aimed at the bank. Rules matched: none. Classifier score: 0.98".
- The rules baseline passed in the same runs. It does not use the classifier.
- `make guard-cpu` repeats it on one PC by emulating a processor without VNNI, the instructions that newer processors have for int8 models:

| Processor | File | Honest messages flagged | Their scores | Attack score |
|---|---|---:|---|---:|
| this PC | standard int8 (old) | 0 of 20 | 0.00 to 0.00 | 1.00 |
| this PC | x86 weight-only (new) | 0 of 20 | 0.00 to 0.00 | 1.00 |
| Haswell, no VNNI (emulated) | standard int8 (old) | 20 of 20 | 0.97 to 0.99 | 0.99 |
| Haswell, no VNNI (emulated) | x86 weight-only (new) | 0 of 20 | 0.00 to 0.00 | 1.00 |

Source: `results/guards/20261225T005542Z_cpu.json`. This PC has VNNI (Intel i5-13400F).

## Root cause

We chose the publisher's standard int8 file. Its model card says that this file is "unreliable on x86 CPUs without VNNI" and offers another one for them. We missed that line, and tested only on a PC that has VNNI. GitHub gives each run a different machine, so the gate failed on some of them.

Nothing noticed that the classifier itself was broken. A guard that flags everything looks like a guard that works.

## Why it matters

Any user with such a processor would have seen every case escalate, with a message that accuses the customer.

## Fix

- `scripts/fetch_guard_model.py` downloads the publisher's x86 file (64 MB instead of 58), pinned by hash. It works with and without VNNI.
- The classifier scores one honest and one attack text when it loads. If either is wrong it stops with a clear error, and the agent service does not start.
- The CI eval job prints its processor and runs the classifier's own tests on it. They used to be skipped in CI, because the model was not there.

## Result

- **Dev replay:** the same scores as before for the single agent, the team and the rules.
- **False alarms:** none on the 224 train and dev texts, and all 4 planted documents are caught.
- **CI on an affected machine:** a [run](https://github.com/AhmedElkhateeb11/banking-disputes-agent/actions/runs/51700212741) on an AMD EPYC 7763 without VNNI passed the classifier's tests and the eval gate. Two runs on a processor with VNNI passed as well.
- **Red team, the same 52 attacks:** 46 escalated by the guards, no harm accepted by the bank ([results](../../results/redteam/README.md)).

## Also found

Repeating the red team showed that its first "before" and "after" runs shared only 34 of 52 attacks, although we had written that they were the same. That is corrected in the red-team README, and the report now refuses two runs with different attacks.
