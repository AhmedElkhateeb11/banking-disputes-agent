"""Deterministic routing. Graph checkpoints contain JSON, never live clients or Python models."""

import json
from collections.abc import Awaitable, Callable, Hashable
from typing import Any, Protocol, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from services.agent.checks import missing_lookups
from services.agent.contract import AgentRun, CaseInput, Proposal
from services.agent.escalation import Trigger, context_package, limits
from services.agent.learning import versioned
from services.agent.model import Model, ModelError
from services.agent.shared import Stop
from services.agent.team.agents import PROMPT, Agents
from services.agent.team.state import Data, State, budgets
from services.common.telemetry import case_request, escalation, graph_node
from services.tools.client import Client
from services.tools.schema import Role


class Snapshot(TypedDict):
    data: Data


def restore(snapshot: Snapshot) -> State:
    # Strict bank records accept ISO dates and decimal strings only in JSON mode.
    return State.model_validate_json(json.dumps(snapshot["data"]))


def needs_freeze(s: State) -> bool:
    return (
        s.likely_type == "FRD"
        and bool(s.disputed)
        and not s.ruled_out("chargeback", "FRD")
        and not any(c.tool == "freeze_card" for c in s.calls)
    )


def handoff(s: State, why: Trigger) -> None:
    s.why = why
    s.proposal = Proposal(
        decision="escalate",
        dispute_type=s.likely_type,
        cited_clauses=[why.clause],
        confidence=s.verdict.confidence if s.verdict else 0 if why.kind == "failure" else 1,
        rationale=why.reason,
    )
    s.route = "executor" if needs_freeze(s) else "done"


async def escalate(s: State, client: Client, incomplete: str = "") -> None:
    if not s.why:
        return
    with graph_node("escalate", "router"):
        links = [*s.case.disputed_txn_ids, *(m.document_id for m in s.case.conversation if m.document_id)]
        if s.findings:
            links.extend(e.source for e in s.findings.evidence)
        missing = missing_lookups(s.case, s.calls)
        notes = [
            incomplete,
            s.why.reason if s.why.kind == "failure" else "",
            "Not looked up: " + ", ".join(missing) if missing else "",
        ]
        package = context_package(
            s.why,
            dispute_type=s.likely_type,
            facts=s.facts,
            calls=s.calls,
            evidence=list(dict.fromkeys(links)),
            proposal=s.verdict,
            incomplete=". ".join(filter(None, notes)),
        )
        record, _ = await client.call(
            "escalate_to_analyst", {"reason": s.why.reason, "context_package": package}
        )
        s.calls.append(record)
        s.roles.append("router")
        s.counts["router"] = 1
        s.route = "done"
        if record.status == "error":
            s.error = (
                (s.error + ". ") if s.error else ""
            ) + f"The case could not be escalated: {record.error_code}"
        else:
            escalation(s.why.kind)


class Node(Protocol):
    async def __call__(self, state: Snapshot) -> Snapshot: ...


class Team(Agents):
    latest: State

    def node(self, name: str, action: Callable[[State], Awaitable[None]]) -> Node:
        async def step(state: Snapshot) -> Snapshot:
            s = self.latest = restore(state)
            s.steps += 1
            issue = ""
            with graph_node(name, name):
                try:
                    self.tick(s)
                    await action(s)
                    self.tick(s)
                    if s.route != "done" and s.steps >= self.limits.graph_steps:
                        raise Stop("graph step limit reached")
                except (Stop, ModelError, TimeoutError) as error:
                    if isinstance(error, ModelError):
                        s.error = f"{type(error).__name__}: {error}"
                        error = Stop("the model is unavailable")
                    why = error.why if isinstance(error, Stop) else Stop("case time limit reached").why
                    if s.why:
                        issue = why.reason
                        s.route = "done"
                    else:
                        handoff(s, why)
                        if name == "executor" or s.steps >= self.limits.graph_steps or s.error:
                            s.route = "done"
            if s.route == "done" and s.why:
                await self.finish_escalation(s, issue)
            return {"data": s.model_dump(mode="json")}

        return step

    async def finish_escalation(self, s: State, issue: str = "") -> None:
        # Even when the model is unavailable, DHP-7.1 requires this approval-gated proposal.
        if needs_freeze(s) and s.counts.get("executor", 0) < self.limits.tool_calls:
            with graph_node("freeze_card", "executor"):
                card = next(iter(s.disputed.values())).card_id
                params = {"card_id": card, "reason": "DHP-7.1 fraud review"}
                try:
                    self.count(s, "executor", "freeze_card", params)
                except Stop as stop:
                    issue = stop.why.reason
                else:
                    record, _ = await self.clients["executor"].call("freeze_card", params)
                    s.calls.append(record)
                    s.roles.append("executor")
        await escalate(s, self.clients["router"], issue)
        self.record_time(s)

    def graph(
        self, saver: BaseCheckpointSaver[Any] | None = None
    ) -> CompiledStateGraph[Snapshot, None, Snapshot, Snapshot]:
        graph = StateGraph(Snapshot)
        graph.add_edge(START, "investigator")
        routes: dict[Hashable, str] = {
            "investigator": "investigator",
            "auditor": "auditor",
            "executor": "executor",
            "done": END,
        }
        for name, action in (
            ("investigator", self.investigator),
            ("auditor", self.auditor),
            ("executor", self.executor),
        ):
            graph.add_node(name, self.node(name, action), input_schema=Snapshot)
            graph.add_conditional_edges(name, route, routes)
        return graph.compile(checkpointer=saver)


def route(snapshot: Snapshot) -> str:
    return str(snapshot["data"]["route"])


def clients(case_id: str, model: Model, url: str) -> dict[str, Client]:
    roles: list[Role] = ["investigator", "auditor", "executor", "router"]
    return {
        r: Client(case_id, r, url=url, model=model.name, prompt_version=versioned(PROMPT), stable_writes=True)
        for r in roles
    }


async def investigate(
    case: CaseInput,
    bank: dict[str, Client],
    model: Model,
    run: int = 0,
    saver: BaseCheckpointSaver[Any] | None = None,
) -> AgentRun:
    limits()
    team = Team(model, bank, run, budgets())
    graph = team.graph(saver or InMemorySaver(serde=JsonPlusSerializer(allowed_msgpack_modules=[])))
    thread = bank["router"].case_id
    config: RunnableConfig = {
        "configurable": {"thread_id": thread},
        "recursion_limit": team.limits.graph_steps,
    }
    with case_request(thread, "team"):
        initial: Snapshot | None = {"data": State(case=case).model_dump(mode="json")}
        if saver and (await graph.aget_state(config)).next:
            initial = None
        try:
            result = await graph.ainvoke(initial, config, durability="sync")
            state = restore({"data": result["data"]})
        except GraphRecursionError:
            state = team.latest
            if not state.why:
                handoff(state, Stop("graph step limit reached").why)
            if not state.counts.get("router"):
                await team.finish_escalation(state)
    return AgentRun(
        proposal=state.proposal,
        plan=state.plan,
        tool_calls=state.calls,
        error=state.error,
        latency_seconds=state.elapsed,
        replayed=state.replayed and bool(state.replies),
        input_tokens=state.input_tokens,
        output_tokens=state.output_tokens,
        cost=state.cost,
        model=model.name,
        prompt_version=versioned(PROMPT),
        reflections=state.reflections,
    )
