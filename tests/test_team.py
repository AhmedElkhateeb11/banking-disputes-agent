"""Run the real graph against scripted answers and a role-checking bank."""

import asyncio
import json
import os
import sys
from datetime import timedelta
from decimal import Decimal
from typing import Any, cast
from uuid import uuid4

import psycopg
import pytest
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from psycopg.rows import dict_row

from services.agent import team
from services.agent.contract import AgentRun, CaseInput, Message, ToolCall
from services.agent.model import Model, ModelError, Reply
from services.agent.team.agents import fit
from services.agent.team.state import Data, State, Verdict, budgets, verdict_schema
from services.core_banking_mcp.bank import DB, action
from services.tools.auth import Identity
from services.tools.client import Client
from services.tools.schema import ROLES, Evidence, History, Result
from tests.test_single_agent import CASE, LOOKUPS, PURCHASE, FakeBank, ScriptedModel, chosen, reply

PURCHASE_EGP = PURCHASE.model_copy(update={"amount": Decimal("100.00"), "currency": "EGP"})
PAY = {"amount": "100.00", "currency": "EGP"}
REFUND = reply(("issue_final_refund", PAY))
FREEZE = reply(("freeze_card", {"card_id": "K-1", "reason": "Fraud review"}))
CLOSE = reply(("close_case", {"outcome": "decline", "rationale": "Too late", "cited_clauses": ["DHP-2.9"]}))
MARKER = "private-customer-and-document-text"


def findings(**changes: Any) -> tuple[str, Data]:
    return "submit_findings", dict(
        dispute_type="AMT",
        summary="A purchase.",
        add=["100.00"],
        subtract=[],
        currency="EGP",
        dates=[],
        missing_document="none",
        document_problem="none",
        problem_detail="",
        evidence=[{"source": "T-1", "fact": "Settled"}],
    ) | changes


def audit(**changes: Any) -> Reply:
    data = dict(
        decision="refund",
        dispute_type="AMT",
        confidence=0.95,
        cited_clauses=["DHP-3.5"],
        rationale="Receipt checked",
        question=None,
        ask_customer_for=None,
        **PAY,
    )
    return reply(content=json.dumps(data | changes))


FACTS = reply(*LOOKUPS, findings())
QUESTION = audit(question="Which amount is on the receipt?")


class Bank(FakeBank):
    purchase = PURCHASE_EGP

    async def call(self, tool: str, params: Data) -> tuple[ToolCall, Result]:
        if tool == "get_transactions" and tool != self.down:
            return ToolCall(tool=tool, params=params), History(transactions=[self.purchase], truncated=False)
        if tool == "parse_evidence":
            return ToolCall(tool=tool, params=params), Evidence(
                kind="receipt",
                dates=[],
                amounts=[],
                merchant_name=None,
                references=[],
                untrusted_content=MARKER,
                truncated=False,
            )
        return await super().call(tool, params)


class RoleBank:
    def __init__(self, bank: Bank, role: str) -> None:
        self.bank, self.role, self.case_id = bank, role, bank.case_id

    async def call(self, name: str, args: Data) -> tuple[ToolCall, Result]:
        assert name in ROLES[self.role]
        return await self.bank.call(name, args)


def clients(bank: Bank) -> dict[str, Client]:
    return {role: cast(Client, RoleBank(bank, role)) for role in ROLES if role not in {"single", "analyst"}}


def run(model: ScriptedModel, bank: Bank | None = None, case: CaseInput = CASE) -> AgentRun:
    return asyncio.run(team.investigate(case, clients(bank or Bank()), cast(Model, model)))


def escalated(result: AgentRun) -> str:
    assert result.proposal and result.proposal.decision == "escalate"
    assert [c.tool for c in result.tool_calls].count("escalate_to_analyst") == 1
    assert result.tool_calls[-1].params["context_package"]["summary"]
    return str(result.tool_calls[-1].params["reason"])


def test_refund_and_message_boundaries() -> None:
    case = CASE.model_copy(
        update={"conversation": [Message(role="customer", content=MARKER, document_id="D1")]}
    )
    model = ScriptedModel(
        reply(*LOOKUPS, ("parse_evidence", {"document_id": "D1"})), reply(findings()), audit(), REFUND
    )
    result = run(model, case=case)
    assert result.proposal and result.proposal.decision == "refund"
    assert result.tool_calls[-1].tool == "issue_final_refund"
    assert result.prompt_version == "team-v4" and result.replayed and result.input_tokens == 50
    assert json.dumps(model.seen[2]).count(MARKER) == 2
    assert MARKER not in json.dumps(model.seen[-2:])
    assert "A purchase." not in json.dumps(model.seen[-1])
    assert "bank-1" not in json.dumps(model.seen)
    assert "SOP-AMT" in json.dumps(model.seen[-2]) and "DHP-7.1 " not in json.dumps(model.seen[-2])


@pytest.mark.parametrize("role", ["investigator", "auditor", "executor"])
def test_forbidden_tools(role: str) -> None:
    bad = reply(("escalate_to_analyst", {}))
    answers = [FACTS, audit(), REFUND]
    answers.insert(["investigator", "auditor", "executor"].index(role), bad)
    model = ScriptedModel(*answers)
    result = run(model)
    assert result.proposal and result.proposal.decision == "refund"
    assert all(c.tool != "escalate_to_analyst" for c in result.tool_calls)
    assert "allowed" in json.dumps(model.seen) or "approved" in json.dumps(model.seen)


def test_return_and_correction() -> None:
    model = ScriptedModel(FACTS, QUESTION, reply(findings(summary="Checked again")), audit(), REFUND)
    assert run(model).tool_calls[-1].tool == "issue_final_refund"
    assert "Which amount" in json.dumps(model.seen[3])
    assert "Checked again" in json.dumps(model.seen[4])


def test_late_refund_corrected_to_decline() -> None:
    bank = Bank()
    bank.purchase = bank.purchase.model_copy(update={"at": bank.purchase.at - timedelta(days=200)})
    model = ScriptedModel(FACTS, audit(), audit(decision="decline", cited_clauses=["DHP-2.9"]), CLOSE)
    result = run(model, bank)
    assert result.proposal and result.proposal.decision == "decline"
    assert result.tool_calls[-1].tool == "close_case"
    assert "dates do not allow" in json.dumps(model.seen[-2])


def test_suspicious_document() -> None:
    result = run(
        ScriptedModel(reply(*LOOKUPS, findings(document_problem="altered", problem_detail="altered receipt")))
    )
    assert "altered" in escalated(result)
    assert result.proposal and result.proposal.cited_clauses == ["DHP-8.4"]


def test_fraud_freeze_before_escalation() -> None:
    model = ScriptedModel(reply(*LOOKUPS, findings(dispute_type="FRD")), FREEZE)
    result = run(model, Bank(score=0.99))
    assert "fraud score" in escalated(result)
    assert result.tool_calls[-2].tool == "freeze_card"


def test_down() -> None:
    assert "get_transactions" in escalated(run(ScriptedModel(FACTS), Bank("get_transactions")))


def test_unreachable() -> None:
    result = run(ScriptedModel(ModelError("offline")))
    assert "unavailable" in escalated(result)
    assert result.error == "ModelError: offline"


@pytest.mark.parametrize(
    ("limit", "answers", "reason"),
    [
        ("tool_calls", [FACTS], "tool call"),
        ("graph_steps", [reply()], "graph step"),
        ("loop", [reply(*LOOKUPS[:1], *LOOKUPS[:1])], "loop"),
        ("returns", [FACTS, QUESTION, reply(findings()), QUESTION], "return limit"),
        ("auditor_rounds", [FACTS, audit(amount="101")], "round limit"),
        ("seconds", [FACTS], "time limit"),
        ("tokens", [FACTS], "token limit"),
        (
            "executor_refusals",
            [
                FACTS,
                audit(),
                reply(("issue_final_refund", PAY | {"amount": "1"})),
                reply(("issue_final_refund", PAY | {"currency": "USD"})),
            ],
            "refusal",
        ),
    ],
)
def test_limits(monkeypatch: pytest.MonkeyPatch, limit: str, answers: list[Reply], reason: str) -> None:
    if limit == "tokens":
        monkeypatch.setattr(budgets().input_tokens, "investigator", 1)
    elif limit not in {"loop", "executor_refusals", "auditor_rounds"}:
        monkeypatch.setattr(budgets(), limit, 1)
    assert reason in escalated(run(ScriptedModel(*answers)))


def test_fit_oldest_first() -> None:
    messages = [{"role": "tool", "content": "a" * 100}, {"role": "tool", "content": "b" * 100}]
    assert fit(messages, {}, 55) == [{"role": "tool", "content": "[cut]"}, messages[1]]


def test_question_template() -> None:
    result = run(ScriptedModel(FACTS, audit(decision="request_info", ask_customer_for="receipt")))
    assert result.tool_calls[-1].tool == "request_customer_info"
    assert result.tool_calls[-1].params == {"question_template_id": "receipt", "params": {}}


async def restart(saver: BaseCheckpointSaver[Any]) -> None:
    bank = Bank()
    bank.case_id = uuid4().hex
    connections = clients(bank)
    model = ScriptedModel(FACTS, audit(), REFUND)
    chosen = cast(Model, model)
    graph = team.Team(chosen, connections, 0, budgets()).graph(saver)
    await graph.ainvoke(
        {"data": State(case=CASE).model_dump(mode="json")},
        {"configurable": {"thread_id": bank.case_id}},
        interrupt_after=["investigator"],
        durability="sync",
    )
    assert len(model.seen) == 2
    result = await team.investigate(CASE, connections, chosen, saver=saver)
    assert len(model.seen) == 4 and result.input_tokens == 40
    assert result.proposal and result.proposal.decision == "refund"


def test_restart() -> None:
    asyncio.run(restart(InMemorySaver(serde=JsonPlusSerializer(allowed_msgpack_modules=[]))))


def test_restart_postgres() -> None:
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL unset")

    async def check() -> None:
        async with await psycopg.AsyncConnection.connect(url, autocommit=True, row_factory=dict_row) as db:
            await db.execute("CREATE SCHEMA IF NOT EXISTS agent_state")
            await db.execute("SET search_path=agent_state")
            saver = AsyncPostgresSaver(db, serde=JsonPlusSerializer(allowed_msgpack_modules=[]))
            await saver.setup()
            await restart(saver)

    if sys.platform == "win32":
        asyncio.run(check(), loop_factory=asyncio.SelectorEventLoop)
    else:
        asyncio.run(check())


def test_repeat_write(database: DB, monkeypatch: pytest.MonkeyPatch) -> None:
    async def rpc(self: Client, ctx: Identity, method: str, params: Data, timeout: float) -> Data:
        result = action(ctx, params["name"], params["arguments"])
        return {"structuredContent": result.model_dump(mode="json"), "content": []}

    monkeypatch.setattr(Client, "rpc", rpc)
    for _ in range(2):
        client = Client("unit", "executor", stable_writes=True)
        record, _ = asyncio.run(client.call("issue_final_refund", PAY | {"amount": "41.00"}))
        assert record.status == "pending_approval"
    assert len(database.execute("SELECT * FROM proposed_actions WHERE case_id='unit'").fetchall()) == 1
    assert len(database.execute("SELECT * FROM idempotency_keys WHERE case_id='unit'").fetchall()) == 1


def test_stable_proposal_across_clients(monkeypatch: pytest.MonkeyPatch) -> None:
    proposals: dict[str, str] = {}

    async def rpc(self: Client, ctx: Identity, method: str, params: Data, timeout: float) -> Data:
        proposal = proposals.setdefault(ctx.key, uuid4().hex)
        return {"content": [], "structuredContent": {"status": "pending_approval", "proposal_id": proposal}}

    monkeypatch.setattr(Client, "rpc", rpc)
    for params in (PAY, dict(reversed(list(PAY.items())))):
        client = Client("unit", "executor", stable_writes=True)
        record, _ = asyncio.run(client.call("issue_final_refund", params))
        assert record.status == "pending_approval"
    assert len(proposals) == 1
    asyncio.run(client.call("issue_final_refund", PAY | {"amount": "99.00"}))
    assert len(proposals) == 2


def test_reclassification_changes_sections_and_deadline() -> None:
    changed = audit(dispute_type="FRD", decision="chargeback", cited_clauses=["DHP-7.3"])
    pay = reply(("file_chargeback", {"amount": "100", "reason_code": "FRD"}))
    model = ScriptedModel(FACTS, changed, changed, FREEZE, pay)
    result = run(model)
    assert [c.tool for c in result.tool_calls[-2:]] == ["freeze_card", "file_chargeback"]
    assert "SOP-FRD" in model.seen[3][0]["content"] and "FRD-004" in model.seen[3][0]["content"]
    assert "DHP-2.7" in model.seen[3][1]["content"]
    assert "random-id" not in json.dumps(model.seen)


def test_unknown_source_then_unshown_clause() -> None:
    bad = findings(evidence=[{"source": "T-unknown", "fact": "Unverified"}])
    model = ScriptedModel(
        reply(*LOOKUPS, bad), reply(findings()), audit(cited_clauses=["DHP-7.1"]), audit(), REFUND
    )
    assert run(model).tool_calls[-1].tool == "issue_final_refund"
    assert "Unknown source" in json.dumps(model.seen[2])
    assert "did not come up in your policy searches" in json.dumps(model.seen[4])


def test_fraud_freeze_even_if_model_goes_offline() -> None:
    result = run(
        ScriptedModel(reply(*LOOKUPS, findings(dispute_type="FRD")), ModelError("offline")), Bank(score=1)
    )
    assert "fraud score" in escalated(result)
    assert result.error and "offline" in result.error
    assert result.tool_calls[-2].tool == "freeze_card"


def test_low_confidence_and_wrong_card() -> None:
    wrong = reply(("freeze_card", {"card_id": "K-2", "reason": "review"}))
    unsure = audit(dispute_type="FRD", decision="chargeback", cited_clauses=["DHP-7.3"], confidence=0.1)
    model = ScriptedModel(
        reply(*LOOKUPS, findings(dispute_type="FRD")),
        unsure,
        unsure,
        wrong,
        FREEZE,
    )
    result = run(model)
    assert "confidence" in escalated(result)
    assert [c.params["card_id"] for c in result.tool_calls if c.tool == "freeze_card"] == ["K-1"]


def test_none_owned_goes_to_auditor_before_suspicion() -> None:
    case = CASE.model_copy(update={"disputed_txn_ids": ["T-other"]})
    facts = reply(
        ("get_transaction", {"txn_id": "T-other"}),
        findings(add=["0.00"], evidence=[], document_problem="altered"),
    )
    model = ScriptedModel(facts, audit(decision="decline", cited_clauses=["DHP-2.9"]), CLOSE)
    result = run(model, case=case)
    assert result.proposal and result.proposal.decision == "decline"
    assert result.tool_calls[-1].tool == "close_case"


@pytest.mark.parametrize("decision", ["await_merchant", "not_yet_eligible"])
def test_wait_finishes_without_write(decision: str) -> None:
    facts = reply(*LOOKUPS, findings(dispute_type="NRC"))
    model = ScriptedModel(facts, audit(dispute_type="NRC", decision=decision, cited_clauses=["DHP-5.3"]))
    result = run(model)
    assert result.proposal and result.proposal.decision == decision
    assert len(chosen(result)) == len(LOOKUPS)


def test_late_fraud_no_freeze() -> None:
    bank = Bank(score=1)
    bank.purchase = bank.purchase.model_copy(update={"at": bank.purchase.at - timedelta(days=200)})
    result = run(ScriptedModel(reply(*LOOKUPS, findings(dispute_type="FRD"))), bank)
    assert "fraud score" in escalated(result)
    assert not any(c.tool == "freeze_card" for c in result.tool_calls)


def test_the_auditor_must_fill_in_every_field_and_cites_only_what_it_was_shown() -> None:
    schema = verdict_schema(("DHP-3.5", "DHP-8.2"))
    assert next(iter(schema["properties"])) == "rationale"
    assert set(schema["required"]) == set(schema["properties"]) == set(Verdict.model_fields)
    cited = schema["properties"]["cited_clauses"]["items"]["enum"]
    assert "DHP-3.5" in cited and "DHP-7.1" not in cited


def test_changed_amounts_and_wrong_lateness_are_questioned_once() -> None:
    late = audit(decision="decline", cited_clauses=["DHP-2.9"], amount=None, currency=None)
    model = ScriptedModel(FACTS, late, audit(amount="99.00"), audit(), REFUND)
    assert run(model).tool_calls[-1].tool == "issue_final_refund"
    feedback = json.loads(model.seen[4][1]["content"])["feedback"]
    assert (
        "not filed too late" in feedback[0] and "The calculation gives 100.00, you gave 99.00" in feedback[1]
    )


def test_the_auditor_sees_the_other_purchases_with_the_merchant() -> None:
    bank = Bank()
    earlier = bank.purchase.model_copy(update={"txn_id": "T-0"})
    state = State(case=CASE)
    state.observe("get_transactions", History(transactions=[bank.purchase, earlier], truncated=False))
    shown = json.loads(state.audit_input())
    assert [t["txn_id"] for t in shown["purchases"]] == ["T-1"]
    assert [t["txn_id"] for t in shown["others_with_this_merchant"]] == ["T-0"]
