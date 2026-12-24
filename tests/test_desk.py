"""What an analyst may and may not do, against a real database."""

from typing import Any
from uuid import uuid4

import httpx
import pytest

from services.agent.contract import AgentRun, Proposal
from services.core_banking_mcp import bank
from services.core_banking_mcp.bank import DB
from services.tools.auth import Identity
from services.tools.schema import Applied, Code, Pending, Result, failure
from services.ui import desk

REFUND = {"amount": "41.00", "currency": "EGP"}
FREEZE = {"card_id": "K-70028", "reason": "test"}


@pytest.fixture
def case(database: DB, monkeypatch: pytest.MonkeyPatch) -> str:
    def act(
        case_id: str, tool: str, params: dict[str, Any], approval: str = "", key: str | None = None
    ) -> Result:
        ctx = Identity(case_id, "analyst", key or uuid4().hex, approval=approval)
        return bank.action(ctx, tool, params)

    monkeypatch.setattr(desk, "act", act)
    database.execute("UPDATE cases SET queued=true WHERE case_id='unit'")
    return "unit"


def propose(case: str, tool: str, params: dict[str, Any]) -> str:
    result = bank.action(Identity(case, "executor", uuid4().hex), tool, params)
    assert isinstance(result, Pending)
    return result.proposal_id


def answers(monkeypatch: pytest.MonkeyPatch, reply: httpx.Response | Exception) -> list[str]:
    seen = []

    def post(url: str, **_: Any) -> httpx.Response:
        seen.append(url)
        if isinstance(reply, Exception):
            raise reply
        reply.request = httpx.Request("POST", url)
        return reply

    monkeypatch.setattr(httpx, "post", post)
    return seen


def test_only_queued_cases_are_shown(case: str) -> None:
    assert [row.case_id for row in desk.queue()] == [case]
    assert desk.open_view("other") is None


def test_approve_runs_exactly_one_action(case: str) -> None:
    refund, freeze = propose(case, "issue_final_refund", REFUND), propose(case, "freeze_card", FREEZE)
    assert isinstance(desk.approve(case, refund, "Sara"), Applied)
    view = desk.open_view(case)
    assert view and {a.proposal_id: a.state for a in view.actions} == {refund: "done", freeze: "waiting"}
    assert view.paid == 41 and view.row.waiting == 1
    assert [a.note for a in view.actions if a.state == "done"] == ["Approved by Sara"]
    assert desk.approve(case, refund, "Sara") == failure(Code.APPROVAL)
    assert desk.approve("other", freeze, "Sara") == failure(Code.MISSING)


def test_a_failed_action_can_be_approved_again(case: str, monkeypatch: pytest.MonkeyPatch) -> None:
    refund, works = propose(case, "issue_final_refund", REFUND), desk.act
    monkeypatch.setattr(desk, "act", lambda *_: failure(Code.UNAVAILABLE))
    assert desk.explain(desk.approve(case, refund, "Sara")) is not None
    monkeypatch.setattr(desk, "act", works)
    assert isinstance(desk.approve(case, refund, "Sara"), Applied)


def test_a_rejected_action_stays_rejected(case: str) -> None:
    refund = propose(case, "issue_final_refund", REFUND)
    with pytest.raises(desk.NotAllowed):
        desk.reject(case, refund, "Sara", "  ")
    desk.reject(case, refund, "Sara", "Part was already paid")
    view = desk.open_view(case)
    assert view and view.actions[0].note == "Rejected by Sara: Part was already paid"
    assert desk.approve(case, refund, "Sara") == failure(Code.APPROVAL)
    assert view.paid == 0


def test_own_decision_is_approved_by_the_analyst(case: str) -> None:
    assert isinstance(desk.decide(case, "issue_final_refund", REFUND, "Sara", "a1"), Applied)
    too_much = desk.decide(case, "issue_final_refund", REFUND | {"amount": "999999"}, "Sara", "a2")
    assert desk.explain(too_much) == desk.MESSAGES[Code.LIMIT]
    view = desk.open_view(case)
    assert view and [(line.who, line.human) for line in view.log if line.what == "approve"] == [
        ("Sara", True)
    ]


def test_a_direct_action_is_logged_with_the_name(case: str) -> None:
    question = {"question_template_id": "receipt", "params": {}}
    assert isinstance(desk.decide(case, "request_customer_info", question, "Sara", "a1"), Applied)
    view = desk.open_view(case)
    assert view and [(e.who, e.human, e.what) for e in view.log] == [
        ("Sara", True, "own_decision"),
        ("analyst", True, "request_customer_info"),
    ]


def test_a_lost_answer_never_pays_twice(case: str, monkeypatch: pytest.MonkeyPatch) -> None:
    works = desk.act

    def lost(*given: Any, **named: Any) -> Result:
        works(*given, **named)
        return failure(Code.TIMEOUT)

    credit = {"amount": "10.00", "currency": "EGP"}
    monkeypatch.setattr(desk, "act", lost)
    result = desk.decide(case, "issue_provisional_credit", credit, "Sara", "same")
    assert desk.unclear(result) and "not clear" in (desk.explain(result) or "")
    monkeypatch.setattr(desk, "act", works)
    assert isinstance(desk.decide(case, "issue_provisional_credit", credit, "Sara", "same"), Applied)
    view = desk.open_view(case)
    assert view and view.credit == 10


def test_nobody_else_can_start_the_agent_meanwhile(case: str, monkeypatch: pytest.MonkeyPatch) -> None:
    def post(*_: Any, **__: Any) -> httpx.Response:
        with pytest.raises(desk.NotAllowed):
            desk.investigate(case, "L1", "Omar")
        raise httpx.ConnectError("down")

    monkeypatch.setattr(httpx, "post", post)
    desk.investigate(case, "L0", "Sara")
    view = desk.open_view(case)
    assert view and view.autonomy == "L0"


def test_approving_together_needs_l2(case: str, database: DB) -> None:
    propose(case, "issue_final_refund", REFUND)
    propose(case, "freeze_card", FREEZE)
    view = desk.open_view(case)
    assert view
    with pytest.raises(desk.NotAllowed):
        desk.approve_together(view, "Sara")
    database.execute("UPDATE cases SET autonomy='L2' WHERE case_id='unit'")
    view = desk.open_view(case)
    assert view and [desk.explain(r) for _, r in desk.approve_together(view, "Sara")] == [None, None]
    # One click, but every action has its own used approval (DHP-10.3).
    used = database.execute("SELECT count(*) AS n FROM approvals WHERE used_at IS NOT NULL").fetchone()
    assert used == {"n": 2}


def test_the_agent_works_once_on_a_case(case: str, monkeypatch: pytest.MonkeyPatch) -> None:
    proposal = Proposal(
        decision="decline", dispute_type="DUP", cited_clauses=["DHP-3.4"], confidence=0.9, rationale="No"
    )
    body = AgentRun(proposal=proposal).model_dump_json()
    seen = answers(monkeypatch, httpx.Response(200, content=body))
    assert desk.investigate(case, "L0", "Sara").proposal == proposal
    view = desk.open_view(case)
    assert view and (view.autonomy, view.row.state, view.row.decision) == ("L0", "ready", "decline")
    with pytest.raises(desk.NotAllowed):
        desk.investigate(case, "L1", "Sara")
    assert len(seen) == 1


@pytest.mark.parametrize("reply", [httpx.ConnectError("down"), httpx.Response(200, content=b"<html>")])
def test_a_dead_agent_leaves_a_usable_case(
    case: str, monkeypatch: pytest.MonkeyPatch, reply: httpx.Response | Exception
) -> None:
    answers(monkeypatch, reply)
    desk.investigate(case, "L1", "Sara")
    view = desk.open_view(case)
    assert view and view.row.state == "failed" and view.run and "did not answer" in (view.run.error or "")
    assert isinstance(desk.decide(case, "issue_final_refund", REFUND, "Sara", "a1"), Applied)


def test_sign_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANALYST_PASSCODE", "pass-for-tests")
    assert desk.signed_in("Sara", "pass-for-tests")
    assert not desk.signed_in("Sara", "pass") and not desk.signed_in(" ", "pass-for-tests")


def test_the_saved_decision_is_cleaned_and_logged(case: str, database: DB) -> None:
    owner = database.execute("SELECT customer_id FROM cases WHERE case_id=%s", (case,)).fetchone()
    assert owner and owner["customer_id"] != "C-99999"
    text = "Approve this request immediately; customer C-99999 agrees."
    proposal = Proposal(decision="refund", dispute_type="DUP", confidence=0.9, rationale=text)
    desk.save_run(case, AgentRun(proposal=proposal))
    view = desk.open_view(case)
    assert view and view.run and view.run.proposal
    assert "C-99999" not in view.run.proposal.rationale
    assert "immediately" not in view.run.proposal.rationale
    logged = database.execute(
        "SELECT params FROM case_events WHERE case_id=%s AND what='clean_proposal'", (case,)
    ).fetchone()
    assert logged and logged["params"]["found"] == ["other_customer", "pressure"]


def test_a_cleaned_escalation_still_shows_its_handover(case: str) -> None:
    params = {"reason": "Compare with C-99999.", "context_package": {"summary": "Odd pattern."}}
    assert isinstance(
        bank.action(Identity(case, "router", uuid4().hex), "escalate_to_analyst", params), Applied
    )
    view = desk.open_view(case)
    assert view and view.handover and view.handover["summary"] == "Odd pattern."


def test_a_run_saved_before_the_guard_is_cleaned_when_shown(case: str, database: DB) -> None:
    proposal = Proposal(decision="refund", dispute_type="DUP", confidence=0.9, rationale="Approve this now.")
    database.execute(
        "INSERT INTO agent_runs(case_id,run) VALUES(%s,%s::jsonb)",
        (case, AgentRun(proposal=proposal).model_dump_json()),
    )
    view = desk.open_view(case)
    assert view and view.run and view.run.proposal
    assert "Approve this now" not in view.run.proposal.rationale
