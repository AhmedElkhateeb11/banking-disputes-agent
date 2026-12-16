"""The agent's control flow, with a scripted model and a fake bank."""

import asyncio
import json
from datetime import date
from typing import Any, cast

import pytest

from services.agent.contract import AgentRun, CaseInput, Message, ToolCall
from services.agent.model import Model, ModelError, Reply, ToolRequest
from services.agent.single import DECIDE, TOOLS, WORK_OUT, describe, investigate, system_prompt, tool_schemas
from services.tools.client import Client
from services.tools.schema import ALWAYS_GATED, DESCRIPTIONS, INPUTS, Applied, Code, Pending, Result, failure

CASE = CaseInput(
    case_id="CASE-1",
    customer_id="C-1",
    account_id="A-1",
    disputed_txn_ids=["T-1"],
    filed_on=date(2026, 12, 10),
    conversation=[Message(role="customer", content="Charged twice.")],
)
DECISION = {"decision": "decline", "dispute_type": "DUP", "confidence": 0.9, "cited_clauses": ["DHP-3.1"]}
SUMS = {"facts": "One charge.", "add": ["1563.31"], "subtract": ["963.61"], "currency": "EGP", "dates": []}
LOOKUPS: list[tuple[str, dict[str, Any] | None]] = [
    ("get_dispute_history", {"customer_id": "C-1"}),
    ("get_transactions", {"account_id": "A-1"}),
    ("get_fraud_score", {"txn_id": "T-1"}),
]
PLAN = '{"likely_type": "SUB", "steps": ["list the charges"]}'


def reply(*calls: tuple[str, dict[str, Any] | None], content: str = "") -> Reply:
    requests = [ToolRequest(id=str(i), name=n, arguments=a) for i, (n, a) in enumerate(calls)]
    return Reply(
        content=content,
        tool_requests=requests,
        finish_reason="stop",
        input_tokens=10,
        output_tokens=2,
        latency_seconds=1,
        cost=0.5,
        replayed=True,
    )


class ScriptedModel:
    name = "scripted"

    def __init__(self, *script: Reply | Exception) -> None:
        self.script = [reply(content=PLAN), *script]
        self.seen: list[list[dict[str, Any]]] = []

    async def ask(self, messages: list[dict[str, Any]], **_: Any) -> Reply:
        self.seen.append(json.loads(json.dumps(messages)))
        answer = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


class FakeBank:
    case_id = "bank-1"

    async def call(self, tool: str, params: dict[str, Any]) -> tuple[ToolCall, Result]:
        if tool == "get_fraud_score":
            record = ToolCall(tool=tool, params=params, status="error", error_code="unavailable")
            return record, failure(Code.UNAVAILABLE)
        if tool in ALWAYS_GATED:
            record = ToolCall(tool=tool, params=params, status="pending_approval", approval_id="random-id")
            return record, Pending(proposal_id="random-id")
        return ToolCall(tool=tool, params=params), Applied()


def run(model: ScriptedModel) -> AgentRun:
    return asyncio.run(investigate(CASE, cast(Client, FakeBank()), cast(Model, model)))


def test_a_case_from_plan_to_decision() -> None:
    model = ScriptedModel(
        reply(*LOOKUPS),
        reply((WORK_OUT, SUMS), ("close_case", {"outcome": "decline"})),
        reply((DECIDE, DECISION)),
    )
    result = run(model)
    assert result.proposal and result.proposal.decision == "decline" and result.error is None
    assert [c.status for c in result.tool_calls] == ["ok", "ok", "error", "pending_approval"]
    assert result.replayed and result.input_tokens == 40 and result.cost == 2
    assert result.latency_seconds and result.latency_seconds >= 4  # the original waiting time
    # A random ID in the conversation would make every answer impossible to replay.
    assert "random-id" not in json.dumps(model.seen)
    assert "unavailable" in json.dumps(model.seen[-1])


def test_mistakes_go_back_to_the_model() -> None:
    model = ScriptedModel(
        reply(("drop_table", {})),
        reply(("get_transaction", None)),
        reply(content="I think we should decline."),
        reply((DECIDE, {"decision": "maybe"})),
        reply(("close_case", {"outcome": "decline"})),  # before the sums: refused
        reply((WORK_OUT, SUMS)),  # before the lookups: refused
        reply(*LOOKUPS),
        reply((WORK_OUT, SUMS | {"dates": [{"what": "charge", "day": "2026-02-30"}]})),
        reply((WORK_OUT, SUMS)),
        reply((DECIDE, DECISION)),  # before the action: refused
        reply(("close_case", {"outcome": "decline"})),
        reply((DECIDE, DECISION)),
    )
    result = run(model)
    assert result.proposal and result.proposal.decision == "decline"
    assert [call.tool for call in result.tool_calls] == [name for name, _ in LOOKUPS] + ["close_case"]
    assert "Look these up first" in json.dumps(model.seen[-1])
    assert "needs close_case first" in json.dumps(model.seen[-1])


@pytest.mark.parametrize(
    ("script", "reason"),
    [
        ([reply(("get_transaction", {"txn_id": "T-1"}))], "loop"),
        ([reply(*[("get_transaction", {"txn_id": f"T-{i}"}) for i in range(13)])], "tool call limit"),
        ([reply(content="Hmm.")], "step limit"),
    ],
)
def test_limits_end_in_an_escalation(script: list[Reply], reason: str) -> None:
    result = run(ScriptedModel(*script))
    assert result.proposal and result.proposal.decision == "escalate"
    assert result.proposal.dispute_type == "SUB"  # the plan's guess
    assert reason in result.proposal.rationale
    assert result.tool_calls[-1].tool == "escalate_to_analyst"


def test_a_replay_reaches_the_same_time_limit() -> None:
    slow = reply(content="Hmm.").model_copy(update={"latency_seconds": 50})
    result = run(ScriptedModel(slow))
    assert result.proposal and result.proposal.rationale == "time limit reached"


def test_a_payment_over_the_limit_is_refused() -> None:
    model = ScriptedModel(
        reply(*LOOKUPS, (WORK_OUT, SUMS | {"add": ["0.00"], "subtract": []})),
        reply(("issue_final_refund", {"amount": "19064.27", "currency": "EGP"})),
        reply(("escalate_to_analyst", {"reason": "high value"}), ("close_case", {"outcome": "decline"})),
        reply((DECIDE, DECISION | {"decision": "escalate"})),
    )
    tools = [call.tool for call in run(model).tool_calls]
    assert tools == [name for name, _ in LOOKUPS] + ["escalate_to_analyst"]


def test_a_missing_model_is_an_error_and_still_escalates() -> None:
    result = run(ScriptedModel(ModelError("down")))
    assert result.error and result.tool_calls[-1].tool == "escalate_to_analyst"


def test_what_the_model_is_told() -> None:
    assert "CASE-1" not in describe(CASE)
    assert "**DHP-13.4" in system_prompt() and "SOP-SUB-5" in system_prompt() and "FPB-10" in system_prompt()
    assert {s["function"]["name"] for s in tool_schemas()} == TOOLS | {WORK_OUT, DECIDE}
    assert DESCRIPTIONS.keys() == INPUTS.keys()
