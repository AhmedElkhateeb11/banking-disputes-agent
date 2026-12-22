# Draft eval cases from failing traces

`make export-candidates` writes these from cases that failed or were escalated in the running system. They are not part of the eval set, and no reported number uses them.

To accept a draft:

1. Work the case with the policy, without looking at `review`, which shows what the agent did.
2. Fill in the fields that are `null`: `split`, `expected_tool_calls`, `must_not_call`, `expected_outcome` and `expected_escalation`. Never choose `heldout`: these cases have already been seen.
3. Give it a normal ID, remove `review`, and add it to `evals/cases/<split>.jsonl`.

The first 20 come from simulator traffic. The simulator replays train and dev cases, so each draft is a known case in which a tool was down; `fixtures` names the tool and the error. The eval runner does not break tools yet, so a draft only tests this once the runner supports it.
