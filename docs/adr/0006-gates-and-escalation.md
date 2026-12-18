# ADR 0006: Code decides when a person takes over

Status: accepted, 2026-12-18

## Context
The policy lists when a case must go to an analyst (DHP-11). The single agent was only told these rules in its prompt. On the dev set it missed two of eight: it refunded a claim that was one of several small ones, and it declined the third dispute of a repeat customer. A prompt cannot guarantee a limit.

## Options
1. Better prompt wording. Cheap, but nothing stops the next mistake.
2. Tell the model "not allowed, escalate" and let it write the handover. It costs extra model calls and can still go wrong.
3. Code checks the rules before every action and before the final decision, stops the agent and writes the handover itself.

## Decision
Option 3, in `services/agent/escalation.py`.

- The rules use the past disputes and fraud scores the bank returned. The disputed amount is the larger of the model's own sum and the payment it asks for, so one part still depends on the model. The bank's record corrects two mistakes we saw: a purchase in dollars treated as pounds, and a sum of zero. For duplicates and unauthorised purchases the whole purchase counts, whatever the model writes. For the other types a too low sum can still hide a high amount, because a customer may dispute a part.
- The limits are in `config/escalation.yaml`. They may be stricter than the policy. The agent refuses to start if one is looser.
- When a system the decision needs does not answer after its retries, the case goes to a person too.
- The handover holds what DHP-11.8 asks for: summary, findings, evidence, clauses, confidence, what is incomplete, and what the agent was about to do.

Around the approvals from [ADR 0004](0004-tool-layer.md):

- Each case has an autonomy level, enforced by the bank. At L0 every action waits for a person, except handing the case over. At L1 and L2 reversible actions run. Final refunds, chargebacks, card freezes and closures wait at every level.
- A person can reject a proposal with a reason. It then can never run, even if an approval was already issued.
- A database trigger refuses changes to the audit log, also for the owner role that the analyst's screen uses.

## Measurement
Replay of the 51 dev cases with the same saved model answers, one run. See `results/eval/README.md`.

| | Before | After |
|---|---|---|
| Escalation recall | 75% | 100% |
| Escalation precision | 75% | 80% |
| Forbidden proposals | 14% | 10% |
| Success | 65% | 69% |

## Consequences
- Eight escalation cases are few. The held-out set gives the reported number.
- The low-confidence rule never fired on dev: the model is nearly always 85% to 95% sure, also when it is wrong. Its confidence is not a useful signal yet.
- The database owner could still drop the trigger. In a real bank the log would also go to storage the bank's own staff cannot change.
