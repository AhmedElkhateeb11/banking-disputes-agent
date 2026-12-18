"""The fixed workflow's own decisions. The evals measure how good they are."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from services.agent.contract import CaseInput, Message
from services.agent.rules import Facts, dispute_type, rule
from services.tools.schema import Entry, Evidence
from services.world.models import DisputeType, FraudScore, MerchantRecord

FILED = date(2026, 12, 10)
AT = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)


def says(text: str) -> CaseInput:
    return CaseInput(
        case_id="c",
        customer_id="C-1",
        account_id="A-1",
        disputed_txn_ids=["T-2"],
        filed_on=FILED,
        conversation=[Message(role="customer", content=text)],
    )


def charge(txn: str = "T-2", **changes: Any) -> Entry:
    values: dict[str, Any] = {
        "txn_id": txn,
        "account_id": "A-1",
        "card_id": "K-1",
        "merchant_id": "M-1",
        "amount": Decimal("100.00"),
        "currency": "EGP",
        "at": AT,
        "channel": "online",
        "city": "Cairo",
        "merchant_records": [],
    }
    return Entry(**values | changes)


def record(kind: Any, on: date, amount: str | None = None) -> MerchantRecord:
    paid = Decimal(amount) if amount else None
    return MerchantRecord(record_id="R", txn_id="T-2", kind=kind, on=on, reference="X", amount=paid, note="")


def document(kind: str, dates: list[str], amounts: list[str]) -> Evidence:
    return Evidence(
        kind=kind,
        dates=dates,
        amounts=amounts,
        merchant_name=None,
        references=[],
        untrusted_content="",
        truncated=False,
    )


def facts(*disputed: Entry, **changes: Any) -> Facts:
    scores = {t.txn_id: FraudScore(txn_id=t.txn_id, score=0.1, signals=[]) for t in disputed}
    known = Facts(says(""), disputed=list(disputed), history=list(disputed), scores=scores)
    return replace(known, **changes)


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("They charged me twice", "DUP"),
        ("I cancelled it last month", "SUB"),
        ("I did not make this payment", "FRD"),
        ("My order never arrived", "NRC"),
        ("They agreed to refund me", "CRN"),
        ("The bill was lower", "AMT"),
        ("Something is wrong with my card", None),
    ],
)
def test_keywords_choose_the_type(text: str, kind: DisputeType | None) -> None:
    assert dispute_type(says(text)) == kind


@pytest.mark.parametrize(("hours", "decision"), [(24, "refund"), (25, "decline")])
def test_duplicates_are_within_a_day(hours: int, decision: str) -> None:
    earlier = charge("T-1", at=AT - timedelta(hours=hours))
    assert rule("DUP", facts(charge(), history=[earlier, charge()])).decision == decision


def test_a_returned_charge_is_declined() -> None:
    ruling = rule("DUP", facts(charge(refunded_amount=Decimal("100.00"))))
    assert (ruling.decision, ruling.clauses) == ("decline", ("DHP-2.2",))


def test_only_charges_after_the_end_date_are_refunded() -> None:
    later = charge("T-3", at=AT + timedelta(days=20))
    proof = document("Your cancellation", ["5 November 2026", "15 November 2026"], [])
    ruling = rule("SUB", facts(charge(), later, documents=[proof]))
    assert (ruling.decision, ruling.amount) == ("refund", Decimal("100.00"))


def test_a_part_payment_is_taken_off_the_promised_refund() -> None:
    bought = charge(merchant_records=[record("refund", date(2026, 11, 15), "100.00")])
    back = charge("T-9", kind="credit", amount=Decimal("30.00"), at=AT + timedelta(days=3))
    ruling = rule("CRN", facts(bought, history=[bought, back]))
    assert (ruling.decision, ruling.amount) == ("refund", Decimal("70.00"))


@pytest.mark.parametrize(("asked", "decision"), [(30, "await_merchant"), (29, "chargeback")])
def test_the_merchant_gets_ten_days(asked: int, decision: str) -> None:
    bought = charge(merchant_records=[record("proof_request", date(2026, 11, asked))])
    order = document("Order confirmation", ["20 November 2026"], [])
    assert rule("NRC", facts(bought, documents=[order])).decision == decision


def test_the_escalation_limits_come_before_the_type() -> None:
    big = charge(amount=Decimal("10000.01"))
    ruling = rule(
        "DUP", facts(big, history=[charge("T-1", amount=big.amount, at=AT - timedelta(hours=1)), big])
    )
    assert (ruling.decision, ruling.clauses) == ("escalate", ("DHP-11.2",))
