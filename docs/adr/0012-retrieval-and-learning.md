# 0012. The agents search the policy, reflect on refusals and read solved cases

## Context

Until now both agents had the policy in their prompt: all of it for the single agent, and the sections of the dispute type for the auditor. `search_policy` (ADR 0010) and `get_customer_memory` (ADR 0011) existed, but no agent used them. A refused answer went back to the model as an error, without a step in which it says what it got wrong.

## Decision

**Retrieval.** The policy leaves the prompts.

- After the plan, code searches the policy for the likely dispute type, with the fixed questions in `config/policy_questions.yaml`. When the facts show another type, it searches again for that one.
- The single agent can also search for more. In the team only the auditor's searches reach the policy: the investigator reads untrusted text and has no access.
- **An agent may cite only clauses that came up in its searches of this case.** Code refuses any other citation, in the decision and in `close_case`. The auditor's answer format does not even allow one.
- If the search does not answer, the case goes to an analyst. Without the policy there is no decision.
- Code also reads the customer's own earlier outcomes and gives them to the agent.

**Reflexion.** Four logged triggers, at most three rounds, then a person takes over:

| Trigger | When |
|---|---|
| `low_confidence` | the agent is less than 0.7 sure of the type and the facts |
| `policy_contradiction` | the dates or rules do not allow the decision or action |
| `failed_validation` | the decision has the wrong shape, or does not match the actions taken |
| `clause_not_retrieved` | it cites a clause that its searches did not find |

The agent writes down its mistake and its next step. Both stay in the case, the trace (`reflect` span) and the workbench. Low confidence is only settled by a new fact: an agent that just states a higher number is stopped, because that would talk its way past the escalation rule.

**Worked examples.** `data/exemplars/` holds two to four solved train cases per dispute type. The kinds of case come from the agent's mistakes on dev. Nothing comes from held-out.

Reflexion and the examples can be switched off (`AGENT_WITHOUT`), and the prompt version in every result says so.

## Options

- **Keep the policy in the prompt.** It is small (about 5,500 tokens) and nothing can be missed. But then the prompt is a second copy of the policy: an update or a withdrawn clause reaches the agents only with a new prompt.
- **Let the model write every search.** That costs extra model calls, and it can forget to search. We keep that option for the single agent, on top of the fixed questions.

## Measured without a model

`make case-recall`: the share of the clauses a case needs that the agent gets to read, on the 134 train and dev cases, with 25 clauses shown each way. The questions were written with these splits, so the held-out number is the one that counts.

| Search with | Clauses found | Cases with every clause |
|---|---:|---:|
| the customer's first message | 52.4% | 58.2% |
| the standard questions, joined into one | 99.0% | 98.5% |
| the standard questions, one by one | 100% | 100% |

What matters is asking about the rules instead of using the customer's words. Eight to ten searches take about 0.3 seconds in all.

## Results with the model

Not measured yet.
