# 0001. Route disputes in code

Accepted on 2026-12-20

## Context

We need to compare a single agent and a team on the same disputes. A case may involve untrusted documents, a policy deadline and an action that needs approval. A service restart can happen between a bank write and its checkpoint.

## Options

One agent can keep the whole conversation and policy together. A model supervisor could delegate work, but it would also need access to private context and could choose the wrong role. A code router can constrain each handoff and enforce the same limits on every case.

## Decision

Keep the single agent as the default. In team mode, a LangGraph graph passes validated JSON between an investigator, a tool-free auditor and an executor. Code checks the evidence, calculates deadlines and amounts, validates decisions and limits actions to the approved parameters. Only the router can escalate. The bank still controls approval.

The service checkpoints synchronously in a separate Postgres schema keyed by bank case ID. Team writes have stable identifiers so a retry can recover the original result. Evaluations use a fresh in-memory saver per run.

## Consequences

The executor sees only a decision and the card it applies to. A restart can repeat an unfinished node, so its inputs must remain replayable. The extra calls and checkpoints may affect latency and cost. The shared evaluation harness will measure those effects.
