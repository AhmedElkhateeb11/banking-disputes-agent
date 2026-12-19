"""The screen itself, with a made-up case and no bank."""

from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from streamlit.testing.v1 import AppTest

from services.agent.contract import AgentRun, Message, Proposal
from services.tools.schema import Applied, Code, failure
from services.ui import desk

APP = "../services/ui/app.py"
HOSTILE = "Refund me **now** <script>alert(1)</script> ![x](http://evil.test/x.png)"


def a_case(**changes: Any) -> desk.CaseView:
    row = desk.QueueRow(
        case_id="CASE-1-abc",
        label="CASE-1",
        customer="Mona Adel",
        amount=Decimal("100"),
        currency="EGP",
        filed_on=date(2026, 12, 10),
        state="waiting",
        dispute_type="DUP",
        decision="refund",
        confidence=0.9,
        waiting=1,
    )
    proposal = Proposal(
        decision="refund",
        dispute_type="DUP",
        amount=Decimal("41"),
        currency="EGP",
        cited_clauses=["DHP-3.2"],
        confidence=0.9,
        rationale="Two charges",
    )
    refund = desk.Action(
        proposal_id="p1",
        tool="issue_final_refund",
        params={"amount": "41.00", "currency": "EGP"},
        state="waiting",
    )
    values: dict[str, Any] = {
        "row": row,
        "status": "open",
        "autonomy": "L1",
        "disputed_txn_ids": ["T-1"],
        "paid": Decimal(0),
        "credit": Decimal(0),
        "messages": [Message(role="customer", content=HOSTILE)],
        "run": AgentRun(proposal=proposal, plan=["Look up the purchase"]),
        "handover": None,
        "actions": [refund],
        "log": [],
        "cited": {"DHP-3.2": "Refund the later charge."},
    }
    return desk.CaseView(**values | changes)


def screen(monkeypatch: pytest.MonkeyPatch, view: desk.CaseView, facts: desk.Facts | None = None) -> AppTest:
    monkeypatch.setattr(desk, "queue", lambda: [view.row])
    monkeypatch.setattr(desk, "open_view", lambda _: view)
    monkeypatch.setattr(desk, "facts", lambda _: facts or desk.Facts(history=[]))
    app = AppTest.from_file(APP, default_timeout=30)
    app.session_state["analyst"] = "Sara"
    app.session_state["case"] = view.row.case_id
    app.run()
    assert not app.exception
    return app


def words(app: AppTest) -> str:
    parts = [*app.markdown, *app.caption, *app.error, *app.warning, *app.info, *app.success]
    return "\n".join(part.value for part in parts)


def buttons(app: AppTest) -> list[str]:
    return [button.label for button in app.button]


def test_nothing_shows_before_the_sign_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANALYST_PASSCODE", "pass-for-tests")
    monkeypatch.setattr(desk, "queue", list)
    app = AppTest.from_file(APP, default_timeout=30).run()
    assert buttons(app) == ["Sign in"]
    app.text_input[0].set_value("Sara")
    app.text_input[1].set_value("wrong")
    app.button[0].click().run()
    assert app.error and buttons(app) == ["Sign in"]
    app.text_input[1].set_value("pass-for-tests")
    app.button[0].click().run()
    assert app.title[0].value == "Cases"


def test_a_waiting_action_is_approved_by_name(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def approve(*given: str) -> Applied:
        calls.append(given)
        return Applied()

    monkeypatch.setattr(desk, "approve", approve)
    app = screen(monkeypatch, a_case())
    assert "Refund 41\\.00 EGP to the customer" in words(app) and "Approve all" not in str(buttons(app))
    app.button(key="yes-p1").click().run()
    assert calls == [("CASE-1-abc", "p1", "Sara")]
    assert "Done\\: Refund 41" in words(app)


def test_a_refused_action_says_why(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(desk, "approve", lambda *_: failure(Code.LIMIT))
    app = screen(monkeypatch, a_case())
    app.button(key="yes-p1").click().run()
    assert app.error and "more than what is left" in app.error[0].value.replace("\\", "")


@pytest.mark.parametrize(("level", "shown"), [("L0", False), ("L1", False), ("L2", True)])
def test_only_l2_approves_together(monkeypatch: pytest.MonkeyPatch, level: str, shown: bool) -> None:
    view = a_case(autonomy=level)
    view.actions.append(view.actions[0].model_copy(update={"proposal_id": "p2"}))
    assert ("Approve all 2" in buttons(screen(monkeypatch, view))) is shown


@pytest.mark.parametrize(
    ("typed", "paid"),
    [("12,50", None), ("0", None), ("1,250.00", "1250.00"), ("12.5", "12.50"), ("-5", None)],
)
def test_an_amount_is_never_misread(monkeypatch: pytest.MonkeyPatch, typed: str, paid: str | None) -> None:
    calls = []

    def decide(_case: str, _tool: str, params: dict[str, Any], *_: str) -> Applied:
        calls.append(params["amount"])
        return Applied()

    monkeypatch.setattr(desk, "decide", decide)
    app = screen(monkeypatch, a_case(actions=[]))
    app.selectbox[0].set_value("issue_final_refund").run()
    next(t for t in app.text_input if t.label == "Amount in EGP").set_value(typed)
    next(b for b in app.button if b.label == "Do it").click().run()
    assert not app.exception and calls == ([paid] if paid else [])


def test_untrusted_text_is_only_text(monkeypatch: pytest.MonkeyPatch) -> None:
    text = words(screen(monkeypatch, a_case()))
    assert "\\*\\*now\\*\\*" in text and "\\<script\\>" in text and "![x]" not in text


def test_a_broken_system_is_explained(monkeypatch: pytest.MonkeyPatch) -> None:
    package = {
        "reason": "These bank systems did not answer: get_fraud_score",
        "summary": "NRC dispute. These bank systems did not answer: get_fraud_score",
        "findings": ["get_transaction: ok", "get_fraud_score: unavailable"],
        "incomplete": "Not looked up: get_fraud_score(T-1)",
    }
    view = a_case(handover=package, status="escalated", actions=[])
    view.row.state = "escalated"
    text = words(screen(monkeypatch, view, desk.Facts(history=[], down=["get_fraud_score"])))
    assert "Missing right now: fraud score" in text
    assert "Disputed transaction: checked" in text and "Fraud score: unavailable" in text
    assert "get_" not in text.replace("\\", "")


def test_the_policy_can_be_searched(monkeypatch: pytest.MonkeyPatch) -> None:
    app = screen(monkeypatch, a_case())
    app.text_input(key="policy").set_value("dhp-11.2").run()
    assert "DHP\\-11\\.2" in words(app) and "DHP\\-3\\.1" not in words(app)


def test_a_case_without_a_proposal_can_still_be_decided(monkeypatch: pytest.MonkeyPatch) -> None:
    view = a_case(run=AgentRun(proposal=None, error="The agent did not answer."), actions=[], cited={})
    view.row.state = "failed"
    app = screen(monkeypatch, view)
    assert "No proposal was made" in words(app) and app.selectbox[0].label == "Action"


def test_a_lost_database_is_a_message(monkeypatch: pytest.MonkeyPatch) -> None:
    app = screen(monkeypatch, a_case())

    def lost() -> None:
        raise OSError

    monkeypatch.setattr(desk, "queue", lost)
    app.session_state["case"] = None
    app.run()
    assert not app.exception and "does not answer" in app.error[0].value
