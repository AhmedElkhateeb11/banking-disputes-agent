# Architecture

One idea shapes the system: **the agent is not trusted.** It can only call tools, and the bank decides what a call may do. A wrong or tricked model can propose a bad action, but it cannot carry one out.

```mermaid
flowchart LR
  analyst([Analyst]) --> ui[Workbench]
  ui -->|signed request| agent[Agent service]
  ui -->|approves or rejects| bank
  agent -->|MCP, one token per role and call| bank[Banking server]
  agent <-->|prompts, answers| model[Model server on Colab, or saved answers]
  bank --> fraud[Fraud score]
  bank --> evidence[Document parser and guard]
  bank --> db[(Postgres and pgvector)]
  agent -->|checkpoints| db
  agent -->|traces, logs, metrics| col[OpenTelemetry Collector]
  col --> tempo[Tempo] & loki[Loki] & prom[Prometheus]
  tempo & loki & prom --> grafana[Grafana]
  sim[Traffic simulator] --> agent
```

`docker compose up` starts everything except the model server. Without one, the agent uses its saved answers.

## Two ways to work a case

**One agent (default).** It has every tool, plans first, then looks things up until it can decide.

**Three agents (`AGENT_MODE=team`).** A router in plain code moves the case between them:

| Agent | Does | Cannot |
|---|---|---|
| Investigator | plans, looks things up, reads documents | propose money or card actions |
| Auditor | checks the facts against the policy, decides, says how sure it is | see the customer's or the documents' raw text |
| Executor | turns the decision into tool calls with exact amounts | change the decision, or see any evidence |

The single agent solves more cases, so it is the default. The team proposes fewer forbidden actions and hands over more cases that it could solve. [ADR 0001](adr/0001-orchestration.md) has the comparison, and the [shadow experiment](experiments/shadow_team_vs_single.md) repeated it on mirrored traffic.

## What code does, not the model

- **Sums and dates.** The model gets finished sentences such as "13 days before filing; the wait is 14 days".
- **Checks.** Code refuses a decision whose amount, dates or clauses do not fit, and says why.
- **Limits.** 12 tool calls, 25 graph steps, 120 seconds, no repeated lookup. At a limit the case goes to a person with everything found so far.
- **Escalation.** Above 10,000 EGP, below 0.7 confidence, a fraud score above 0.8, three disputes in 90 days, or a suspicious text ([ADR 0006](adr/0006-gates-and-escalation.md)).

## Tools

The banking server is an MCP server. Every call has a typed input and output, a timeout, and errors with a code that says whether a retry makes sense. Writes carry a key, so a retry never pays twice ([ADR 0004](adr/0004-tool-layer.md)).

| Kind | Tools | Approval |
|---|---|---|
| Lookups | customer, transactions, merchant, dispute history, fraud score, document, policy search, earlier outcomes | none |
| Reversible | ask the customer, provisional credit, hand over to an analyst | credit above 2,000 EGP |
| Irreversible | final refund, chargeback, card freeze, closing the case | always |

Database rules keep a case to its own customer's rows. An approval is for one exact action and works once.

## Memory

| Memory | Holds | Written by | Kept |
|---|---|---|---|
| Case state | plan, findings, progress | the agent | survives a restart; there is no automatic clean-up yet |
| Policy | clauses with their IDs, searched by words and by meaning ([ADR 0010](adr/0010-policy-retrieval.md)) | the bank's owner role only | per policy version |
| Earlier outcomes | what was decided for this customer ([ADR 0011](adr/0011-episodic-memory.md)) | code, after an approved closure | 24 months |
| Fraud advisories | temporary warnings about merchants | the bank | until their end date |

## Models

Everything runs on open models: Qwen3.5-9B for the agent, Gemma 4 12B for the comparison and gpt-oss-20b as the judge. Qwen solved 56 of 67 development cases, Gemma 41 ([ADR 0013](adr/0013-model-comparison.md)). Files and server are pinned in `config/models.yaml` ([ADR 0005](adr/0005-model-serving.md)). Every answer is saved with a key made from the model, the prompt and the settings, so any reported run repeats without a GPU ([ADR 0002](adr/0002-response-cache.md)).

## More

- Threats and defences: [MAESTRO](security/maestro.md), [ADR 0009](adr/0009-guards-and-red-teaming.md)
- Alerts and the simulator: [runbook](runbooks/alerts.md)
- What went wrong and how it was fixed: [root-cause analyses](rca/)
