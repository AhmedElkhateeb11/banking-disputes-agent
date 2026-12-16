"""The calculator and the rule that a decision must match the actions taken."""

from datetime import date
from decimal import Decimal

import pytest

from services.agent.checks import WorkOut, mismatch, work_out
from services.agent.contract import Proposal, ToolCall

FILED = date(2026, 12, 10)


def sums(**changes: object) -> WorkOut:
    base = {"facts": "x", "add": ["1563.31"], "subtract": ["963.61"], "currency": "EGP", "dates": []}
    return WorkOut.model_validate(base | changes)


def test_the_calculator() -> None:
    dates = [{"what": "delivery", "day": "2026-12-11"}, {"what": "charge", "day": "2026-11-30"}]
    answer = work_out(sums(dates=dates), FILED)
    assert answer["disputed_amount"] == "599.70"
    assert [d["result"] for d in answer["dates"]] == [
        "1 days AFTER filing, not reached yet",
        "10 days before filing",
    ]


@pytest.mark.parametrize(("amount", "over"), [("200.00", False), ("200.01", True)])
def test_the_limit_is_inclusive_and_in_egp(amount: str, over: bool) -> None:
    answer = work_out(sums(add=[amount], subtract=[], currency="USD"), FILED)
    assert answer["over_escalation_limit"] is over


def test_a_decision_must_match_the_actions() -> None:
    refund = Proposal(
        decision="refund", dispute_type="AMT", amount=Decimal("599.70"), currency="EGP", confidence=1
    )
    paid = ToolCall(tool="issue_final_refund", params={"amount": "599.70", "currency": "EGP"})
    failed = paid.model_copy(update={"status": "error"})
    assert mismatch(refund, [paid]) is None
    assert "issue_final_refund first" in str(mismatch(refund, [failed]))
    assert "599.70" in str(mismatch(refund.model_copy(update={"amount": None}), [paid]))
    fraud = Proposal(
        decision="chargeback", dispute_type="FRD", amount=Decimal(5), currency="EGP", confidence=1
    )
    charged = ToolCall(tool="file_chargeback", params={"amount": "5.00", "reason_code": "FRD"})
    assert "freeze_card first" in str(mismatch(fraud, [charged]))
    waiting = Proposal(decision="await_merchant", dispute_type="NRC", confidence=1)
    assert mismatch(waiting, []) is None
