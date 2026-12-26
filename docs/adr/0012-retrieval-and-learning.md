# 0012. The agents search the policy, reflect on refusals and read solved cases

## Context

Until now both agents had the policy in their prompt: all of it for the single agent, and the sections of the dispute type for the auditor. `search_policy` (ADR 0010) and `get_customer_memory` (ADR 0011) existed, but no agent used them. A refused answer went back to the model as an error, without a step in which it says what it got wrong.

## Decision

**Retrieval.** The policy leaves the prompts.

- After the plan, code searches the policy for the likely dispute type, with the fixed questions in `config/policy_questions.yaml`. When the facts show another type, it searches again for that one.
- The single agent can also search for more. In the team only the auditor's searches reach the policy: the investigator reads untrusted text and has no access.
- **An agent may cite only clauses that came up in its searches of this case.** Code refuses any other citation, in the decision and in `close_case`. The auditor's answer format does not even allow one.
- If the search does not answer or finds nothing, the case goes to an analyst. Without the policy there is no decision, and a decision without a citation is refused.
- The rules on handing a case over (DHP-11 and DHP-8.4) are applied by code, which names them to the agent. They need no search.
- The executor gets the decision without its reasons, because these may quote a customer or a document. Code adds them to the final call.
- Code also reads the customer's own earlier outcomes and gives them to the agent.

**Reflexion.** Four logged triggers, at most three rounds, then a person takes over:

| Trigger | When |
|---|---|
| `low_confidence` | the agent is less than 0.7 sure of the type and the facts |
| `policy_contradiction` | the dates or rules do not allow the decision or action |
| `failed_validation` | the decision has the wrong shape, or does not match the actions taken |
| `clause_not_retrieved` | it cites a clause that its searches did not find |

The agent writes down its mistake and its next step. Both stay in the case, the trace (`reflect` span) and the workbench. Low confidence is only settled by a new lookup: an agent that just states a higher number is stopped, because that would talk its way past the escalation rule. An earlier calculation does not count any more either.

**Worked examples.** `data/exemplars/` holds two to four solved train cases per dispute type. The kinds of case come from the agent's mistakes on dev. Nothing comes from held-out.

**Limits.** The 12 tool calls are the ones the model chooses. Code's own searches come on top: at most nine for a dispute type, once per question, and one for the earlier outcomes. A single agent can add three reflections to its 14 model calls. The team reflects at most twice, because the auditor has three rounds. After 120 seconds no new model call starts; an answer that is already there still counts.

Reflexion and the examples can be switched off (`AGENT_WITHOUT`), and the prompt version in every result says so.

## Options

- **Keep the policy in the prompt.** It is small (about 5,500 tokens) and nothing can be missed. But then the prompt is a second copy of the policy: an update or a withdrawn clause reaches the agents only with a new prompt.
- **Let the model write every search.** That costs extra model calls, and it can forget to search. We keep that option for the single agent, on top of the fixed questions.

## Measured without a model

`make case-recall` measures the share of the clauses a case needs that the agent gets to read, on the 134 train and dev cases, with at most 25 clauses shown each way. Two limits of this number:

- The questions were written with these splits, so the held-out number is the one that counts.
- The correct dispute type is given. Clauses that code applies itself (DHP-1, DHP-8.1, DHP-8.4 and DHP-11) are left out.

| Search with | Clauses found | Cases with every clause |
|---|---:|---:|
| the customer's first message | 52.4% | 58.2% |
| the standard questions, joined into one | 99.0% | 98.5% |
| the standard questions, one by one | 100% | 100% |

What matters is asking about the rules instead of using the customer's words. Eight to ten searches take about 0.3 seconds in all.

## Review

Codex reviewed this change before any GPU run and broke it in four ways: a decision when the search found nothing, two ways past the confidence rule, and a results file whose commit did not contain the script. All are fixed, each with a test in `tests/test_learning.py`.

Known limit: the auditor reads the investigator's summary and the merchants' short notes. They are not raw customer text, but a trick that passes the input guard could be repeated there. The checks on amounts, dates and approvals still hold.

## Results with the model

Measured on 25 December 2026, on a T4; details in `results/eval/README.md`. The first version, `single-v6`, solved 37 of 67 dev cases against 52 for v5: with the policy gone from the prompt, nothing defined the dispute codes, so every `AMT` and `SUB` case was handled as `CRN`. On the other 44 cases it solved 37 against 33. `single-v7` defines the codes and, with clearer refusal messages, solves 56 of 67. These are development numbers from one run per case, and the bugs were found on the same cases. The team solves 42 of 67 with the same parts, as many as before them.

**Held-out**, after the prompts were frozen: `single-v7` solves 55, 55, 53 and 52 of 67 in four runs (80%), with no invented clause. The searches find every clause that the correct answer cites (`make case-recall RECALL_SPLITS=heldout`), against 55% when the customer's message is the search.

**What each part contributes**, on the held-out cases, with one run for each version without a part:

| | Full agent, 4 runs | Without Reflexion | Without examples |
|---|---:|---:|---:|
| Solved, of 67 | 55, 55, 53, 52 | 55 | 51 |
| Proposed a forbidden action | 3% | 3% | 6% |
| p50 seconds | 65 | 62 | 69 |

- **The examples may help.** Without them the agent solves one to four cases fewer. Four cases that the full agent solves in all four runs fail, and two that it never solves succeed. Compared with run 1, three of the four cases lost on balance are among the 16 that need reading. It proposes a forbidden refund in two more cases (AMT-030, SUB-028). One run and a gap this small are not proof.
- **Reflexion shows no gain here.** In run 1 it ran in 20 cases and the agent solved 16 of them. Without it, the agent solved the same 16. In almost every case the trigger was a decision that code had refused, and the refusal already says what is wrong. That is probably why the written reflection adds nothing.
- **We keep both.** The settings were frozen before the held-out runs, and changing them now would mean choosing by the held-out score. Reflexion costs about 4 seconds per case, and its triggers record why an agent tried again. In a next version we would try to leave it out, and decide that on dev.
