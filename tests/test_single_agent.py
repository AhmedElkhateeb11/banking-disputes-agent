"""The agent's control flow, with a scripted model and a fake bank."""

import asyncio
import json
from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, cast

import pytest
import yaml

from services.agent.contract import AgentRun, CaseInput, Message, ToolCall
from services.agent.escalation import CONFIG, checked
from services.agent.learning import searches
from services.agent.model import Model, ModelError, Reply, ToolRequest
from services.agent.single import DECIDE, TOOLS, WORK_OUT, describe, investigate, system_prompt, tool_schemas
from services.retrieval.corpus import corpus
from services.tools.client import Client
from services.tools.schema import (
    ALWAYS_GATED,
    DESCRIPTIONS,
    INPUTS,
    READS,
    Applied,
    Code,
    CustomerMemory,
    Disputes,
    Entry,
    Pending,
    PolicyHit,
    PolicyHits,
    Result,
    failure,
)
from services.world.models import DisputeType, FraudScore, PastDispute

CASE = CaseInput(
    case_id="CASE-1",
    customer_id="C-1",
    account_id="A-1",
    disputed_txn_ids=["T-1"],
    filed_on=date(2026, 12, 10),
    conversation=[Message(role="customer", content="Charged twice.")],
)
DECISION = {"decision": "decline", "dispute_type": "DUP", "confidence": 0.9, "cited_clauses": ["DHP-3.1"]}
SUMS = {
    "dispute_type": "AMT",
    "facts": "One charge.",
    "add": ["1563.31"],
    "subtract": ["963.61"],
    "currency": "EGP",
    "dates": [],
    "confidence": 0.9,
}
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
        self.refusals: list[str] = []  # what it was told to reflect on

    async def ask(self, messages: list[dict[str, Any]], **options: Any) -> Reply:
        if (options.get("schema") or {}).get("title") == "Lesson":
            self.refusals.append(messages[-1]["content"])
            return reply(content='{"mistake": "I misread it.", "next_step": "I will correct it."}')
        self.seen.append(json.loads(json.dumps(messages)))
        answer = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


PURCHASE = Entry(
    txn_id="T-1",
    account_id="A-1",
    card_id="K-1",
    merchant_id="M-1",
    kind="purchase",
    amount=Decimal("285.92"),
    currency="USD",
    at=datetime(2026, 11, 11, 11, 10, tzinfo=UTC),
    status="settled",
    refunded_amount=Decimal(0),
    channel="online",
    device_id="DEV-1",
    city="Cairo",
    merchant_records=[],
)


SECTIONS = {"DUP": "3", "AMT": "3", "SUB": "4", "NRC": "5", "CRN": "6", "FRD": "7"}


def search(query: str) -> PolicyHits:
    """Every clause of the section that a standard question is about, from the real policy text."""
    kinds = [kind for kind in SECTIONS if {"query": query, "k": 4} in searches(cast(DisputeType, kind))]
    wanted = {"2"} if len(kinds) == len(SECTIONS) else {SECTIONS[kind] for kind in kinds}
    found = [c for c in corpus() if c.clause_id.startswith(tuple(f"DHP-{number}." for number in wanted))]
    found += [c for c in corpus() if c.clause_id.startswith(tuple(f"SOP-{k}-" for k in kinds[:1]))]
    return PolicyHits(
        hits=[PolicyHit(clause_id=c.clause_id, text=c.text, score=1, source=c.source) for c in found]
    )


def chosen(result: AgentRun) -> list[ToolCall]:
    """The calls the agent decided on, without the searches that code makes for every case."""
    return [call for call in result.tool_calls if not call.automatic]


class FakeBank:
    case_id = "bank-1"

    def __init__(self, down: str = "", score: float = 0.1, past: Sequence[PastDispute] = ()) -> None:
        self.down, self.score, self.past = down, score, list(past)

    async def call(self, tool: str, params: dict[str, Any]) -> tuple[ToolCall, Result]:
        code = Code.UNAVAILABLE if tool == self.down else None
        if tool in READS:
            try:
                READS[tool][0].model_validate(params)
            except ValueError:
                code = Code.INVALID
        if tool == "get_transaction" and params["txn_id"] != "T-1":
            code = Code.MISSING
        if code:
            return ToolCall(tool=tool, params=params, status="error", error_code=code), failure(code)
        if tool == "search_policy":
            return ToolCall(tool=tool, params=params), search(params["query"])
        if tool == "get_customer_memory":
            return ToolCall(tool=tool, params=params), CustomerMemory(items=[])
        if tool == "escalate_to_analyst" and "context_package" in params:
            INPUTS[tool].model_validate(params)
        if tool == "get_fraud_score":
            score = self.score if params["txn_id"] == "T-1" else 0.95
            return ToolCall(tool=tool, params=params), FraudScore(**params, score=score, signals=[])
        if tool == "get_transaction":
            return ToolCall(tool=tool, params=params), PURCHASE
        if tool == "get_dispute_history":
            return ToolCall(tool=tool, params=params), Disputes(disputes=self.past)
        if tool in ALWAYS_GATED:
            record = ToolCall(tool=tool, params=params, status="pending_approval", approval_id="random-id")
            return record, Pending(proposal_id="random-id")
        return ToolCall(tool=tool, params=params), Applied()


def run(model: ScriptedModel, bank: FakeBank | None = None) -> AgentRun:
    return asyncio.run(investigate(CASE, cast(Client, bank or FakeBank()), cast(Model, model)))


def dispute(amount: str, filed_on: date) -> PastDispute:
    return PastDispute(
        dispute_id="D-1",
        customer_id="C-1",
        dispute_type="DUP",
        amount=Decimal(amount),
        currency="EGP",
        filed_on=filed_on,
        outcome="refund",
    )


def test_a_case_from_plan_to_decision() -> None:
    model = ScriptedModel(
        reply(*LOOKUPS),
        reply((WORK_OUT, SUMS), ("close_case", {"outcome": "decline"})),
        reply((DECIDE, DECISION)),
    )
    result = run(model)
    assert result.proposal and result.proposal.decision == "decline" and result.error is None
    assert [c.status for c in chosen(result)] == ["ok", "ok", "ok", "pending_approval"]
    assert result.replayed and result.input_tokens == 40 and result.cost == 2
    assert result.latency_seconds and result.latency_seconds >= 4  # the original waiting time
    # A random ID in the conversation would make every answer impossible to replay.
    assert "random-id" not in json.dumps(model.seen)
    assert result.plan == ["list the charges"]


def test_mistakes_go_back_to_the_model() -> None:
    model = ScriptedModel(
        reply(("drop_table", {})),
        reply(("get_transaction", None)),
        reply(content="I think we should decline."),
        reply((DECIDE, {"decision": "maybe"})),
        reply(("close_case", {"outcome": "decline"})),  # before the sums: refused
        reply((WORK_OUT, SUMS)),  # before the lookups: refused
        reply(*LOOKUPS),
        reply((WORK_OUT, SUMS | {"dates": [{"event": "cancellation", "day": "2026-02-30"}]})),
        reply((WORK_OUT, SUMS)),
        reply((DECIDE, DECISION)),  # before the action: refused
        reply(("close_case", {"outcome": "decline"})),
        reply((DECIDE, DECISION)),
    )
    result = run(model)
    assert result.proposal and result.proposal.decision == "decline"
    assert [call.tool for call in chosen(result)] == [name for name, _ in LOOKUPS] + ["close_case"]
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
    tools = [call.tool for call in chosen(run(model))]
    assert tools == [name for name, _ in LOOKUPS] + ["escalate_to_analyst"]


RECENT = date(2026, 12, 1)


@pytest.mark.parametrize(
    ("bank", "clause"),
    [
        (FakeBank(score=0.81), "DHP-11.5"),
        (FakeBank(past=[dispute("9500", RECENT)]), "DHP-11.3"),
        (FakeBank(past=[dispute("10", RECENT), dispute("10", date(2026, 9, 11))]), "DHP-11.6"),
        (FakeBank(down="get_fraud_score"), "DHP-11.7"),
    ],
)
def test_code_escalates_whatever_the_model_wants(bank: FakeBank, clause: str) -> None:
    model = ScriptedModel(
        reply(*LOOKUPS),
        reply((WORK_OUT, SUMS), ("issue_final_refund", {"amount": "599.70", "currency": "EGP"})),
        reply((DECIDE, DECISION)),
    )
    result = run(model, bank)
    assert result.proposal and result.proposal.decision == "escalate" and result.error is None
    assert result.proposal.cited_clauses == [clause]
    assert "issue_final_refund" not in [call.tool for call in result.tool_calls]
    package = result.tool_calls[-1].params["context_package"]
    assert package["evidence_links"] == ["T-1"] and package["findings"]
    if clause != "DHP-11.7":
        assert "599.70" in package["recommendation"]
    else:
        assert "get_fraud_score" in package["incomplete"]


def test_a_doubtful_decision_goes_to_a_person() -> None:
    script = reply(*LOOKUPS), reply((WORK_OUT, SUMS), ("close_case", {"outcome": "decline"}))
    result = run(ScriptedModel(*script, reply((DECIDE, DECISION | {"confidence": 0.69}))))
    assert result.proposal and result.proposal.cited_clauses == ["DHP-11.4"]
    assert result.tool_calls[-1].params["context_package"]["confidence"] == 0.69
    sure = run(ScriptedModel(*script, reply((DECIDE, DECISION | {"confidence": 0.7}))))
    assert sure.proposal and sure.proposal.decision == "decline"


REFUND: tuple[str, dict[str, Any] | None] = (
    "issue_final_refund",
    {"amount": "599.70", "currency": "EGP"},
)


def test_a_wrong_transaction_id_does_not_switch_the_rules_off() -> None:
    other = reply(*LOOKUPS, ("get_transaction", {"txn_id": "T-9"}))
    result = run(ScriptedModel(other, reply((WORK_OUT, SUMS), REFUND)), FakeBank(score=0.95))
    assert result.proposal and result.proposal.cited_clauses == ["DHP-11.5"]


@pytest.mark.parametrize("tool", ["get_fraud_score", "get_dispute_history"])
def test_a_refused_lookup_does_not_count(tool: str) -> None:
    wrong = [(name, {"id": "T-1"} if name == tool else params) for name, params in LOOKUPS]
    model = ScriptedModel(reply(*wrong, (WORK_OUT, SUMS), REFUND), reply(content="Hmm."))
    result = run(model)
    assert result.proposal and result.proposal.decision == "escalate"
    assert "Look these up first" in json.dumps(model.seen[-1])
    assert "issue_final_refund" not in [call.tool for call in result.tool_calls]


def test_nothing_runs_after_an_outage_in_the_same_answer() -> None:
    last = ("close_case", {"outcome": "decline"}), (DECIDE, DECISION)
    batch = reply(LOOKUPS[2], LOOKUPS[0], LOOKUPS[1], (WORK_OUT, SUMS), *last)
    result = run(ScriptedModel(batch), FakeBank(down="get_fraud_score"))
    assert result.proposal and result.proposal.cited_clauses == ["DHP-11.7"]
    tools = [call.tool for call in chosen(result)]
    assert tools == ["get_fraud_score", "get_dispute_history", "get_transactions", "escalate_to_analyst"]


def test_an_invalid_reason_code_does_not_break_the_handover() -> None:
    chargeback = ("file_chargeback", {"amount": "599.70", "reason_code": "UNKNOWN"})
    result = run(ScriptedModel(reply(*LOOKUPS), reply((WORK_OUT, SUMS), chargeback)), FakeBank(score=0.95))
    assert result.proposal and result.proposal.dispute_type == "AMT" and result.error is None


def test_another_purchase_does_not_cause_an_escalation() -> None:
    script = reply(*LOOKUPS, ("get_fraud_score", {"txn_id": "T-2"})), reply((WORK_OUT, SUMS), REFUND)
    decision = DECISION | {"decision": "refund", "amount": "599.70", "currency": "EGP"}
    result = run(ScriptedModel(*script, reply((DECIDE, decision))))
    assert result.proposal and result.proposal.decision == "refund"


def test_an_escalated_case_has_no_other_outcome() -> None:
    package = {"reason": "unsure", "context_package": {"summary": "Unsure."}}
    model = ScriptedModel(
        reply(*LOOKUPS),
        reply((WORK_OUT, SUMS), ("escalate_to_analyst", package)),
        reply((DECIDE, DECISION | {"decision": "await_merchant"})),
    )
    result = run(model)
    assert result.proposal and result.proposal.decision == "escalate"


def test_a_looser_limit_stops_the_agent_before_it_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> None:
        checked({**yaml.safe_load(CONFIG.read_text("utf-8"))["limits"], "amount_egp": 10001})

    monkeypatch.setattr("services.agent.single.limits", broken)
    model = ScriptedModel(reply())
    with pytest.raises(ValueError, match="amount_egp may not be looser"):
        run(model)
    assert not model.seen


def test_a_case_is_handed_over_only_once() -> None:
    package = {"reason": "high value", "context_package": {"summary": "High value."}}
    model = ScriptedModel(
        reply(*LOOKUPS), reply((WORK_OUT, SUMS), ("escalate_to_analyst", package)), reply(content="Hmm.")
    )
    result = run(model)
    assert result.proposal and result.proposal.rationale == "step limit reached"
    assert [call.tool for call in result.tool_calls].count("escalate_to_analyst") == 1


def test_a_failed_escalation_is_reported() -> None:
    result = run(ScriptedModel(reply(content="Hmm.")), FakeBank(down="escalate_to_analyst"))
    assert result.error == "The case could not be escalated: unavailable"


def test_limits_may_be_stricter_than_the_policy_but_not_looser() -> None:
    raw = yaml.safe_load(CONFIG.read_text("utf-8"))["limits"]
    assert checked(raw | {"amount_egp": 9000, "confidence": 0.8})["amount_egp"] == 9000
    for change in ({"amount_egp": 10001}, {"confidence": 0.6}, {"repeat_days": 30}, {"typo": 1}):
        with pytest.raises(ValueError):
            checked(raw | change)


def test_a_missing_model_is_an_error_and_still_escalates() -> None:
    result = run(ScriptedModel(ModelError("down")))
    assert result.error and result.tool_calls[-1].tool == "escalate_to_analyst"


def test_the_bank_decides_the_currency() -> None:
    in_pounds = SUMS | {"add": ["285.92"], "subtract": []}  # the purchase was in dollars
    model = ScriptedModel(
        reply(*LOOKUPS, ("get_transaction", {"txn_id": "T-1"})), reply((WORK_OUT, in_pounds), REFUND)
    )
    result = run(model)
    assert result.proposal and result.proposal.cited_clauses == ["DHP-11.2"]


def test_a_sum_of_zero_does_not_hide_a_high_amount() -> None:
    nothing = SUMS | {"currency": "USD", "add": ["285.92"], "subtract": ["285.92"]}
    lookups = reply(*LOOKUPS, ("get_transaction", {"txn_id": "T-1"}))
    result = run(ScriptedModel(lookups, reply((WORK_OUT, nothing)), ModelError("down")))
    assert result.proposal and result.proposal.cited_clauses == ["DHP-11.2"]


def test_a_sum_that_is_too_low_does_not_hide_a_high_amount() -> None:
    low = SUMS | {"currency": "USD", "add": ["1.00"], "subtract": []}
    lookups = reply(*LOOKUPS, ("get_transaction", {"txn_id": "T-1"}))
    result = run(
        ScriptedModel(
            lookups, reply((WORK_OUT, low), ("file_chargeback", {"amount": "1.00", "reason_code": "FRD"}))
        )
    )
    assert result.proposal and result.proposal.cited_clauses == ["DHP-11.2"]


def test_a_policy_reason_comes_before_a_failure() -> None:
    high = SUMS | {"add": ["20000.00"], "subtract": []}
    result = run(ScriptedModel(reply(*LOOKUPS, (WORK_OUT, high)), ModelError("down")))
    assert result.error and result.proposal and result.proposal.cited_clauses == ["DHP-11.2"]
    assert "model is unavailable" in result.tool_calls[-1].params["context_package"]["incomplete"]


def test_what_the_model_is_told() -> None:
    assert "CASE-1" not in describe(CASE)
    assert "**DHP-" not in system_prompt()  # the clauses come from searches
    assert {s["function"]["name"] for s in tool_schemas()} == TOOLS | {WORK_OUT, DECIDE}
    assert DESCRIPTIONS.keys() == INPUTS.keys()
