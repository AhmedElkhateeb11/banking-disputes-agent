"""Date rules in code: one day too early or too late changes the answer, and no correct answer is blocked."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from functools import cache
from typing import Any

import pytest

from evals.oracle import Facts
from evals.run import to_input
from evals.schema import EvalCase
from scripts.human.build import cases, world
from scripts.worldgen.build import build
from services.agent.deadlines import Check, Event, Known, check
from services.tools.schema import Business, Entry, Notice
from services.world.models import DisputeType, MerchantRecord
from services.world.policy import advisories

FILED = date(2026, 12, 10)


def purchase(txn: str = "T-1", ago: int = 20, hours: float = 0, **more: Any) -> Entry:
    at = datetime(2026, 12, 10, 12, tzinfo=UTC) - timedelta(days=ago) + timedelta(hours=hours)
    base: dict[str, Any] = {
        "txn_id": txn,
        "account_id": "A-1",
        "card_id": "K-1",
        "merchant_id": "M-1",
        "amount": Decimal("100.00"),
        "currency": "EGP",
        "at": at,
        "channel": "online",
        "city": "Cairo",
        "merchant_records": [],
    }
    return Entry(**base | more)


def record(kind: Any, ago: int) -> MerchantRecord:
    on = FILED - timedelta(days=ago)
    return MerchantRecord(record_id="R", txn_id="T-1", kind=kind, on=on, reference="X", note="")


def ruled_out(kind: DisputeType, known: Known, **stated: date) -> set[str]:
    events: dict[Event, date] = {**stated}  # type: ignore[dict-item]
    return {decision for item in check(kind, known, events) for decision in item.rules_out}


@pytest.mark.parametrize(("ago", "too_early"), [(13, True), (14, False)])
def test_a_refund_waits_fourteen_days(ago: int, too_early: bool) -> None:
    """The mistake that started this: the agent took day 13 for day 14, and a person approved the refund."""
    known = Known(FILED, [purchase(merchant_records=[record("refund", ago)])])
    assert ("refund" in ruled_out("CRN", known)) is too_early


@pytest.mark.parametrize(("ago", "out"), [(10, "chargeback"), (11, "await_merchant")])
def test_the_merchant_has_ten_days(ago: int, out: str) -> None:
    known = Known(FILED, [purchase(merchant_records=[record("proof_request", ago)])])
    assert ruled_out("NRC", known) == {out}


@pytest.mark.parametrize(("hours", "apart"), [(24, False), (24.1, True)])
def test_duplicates_are_at_most_a_day_apart(hours: float, apart: bool) -> None:
    later = purchase("T-2", hours=hours)
    assert ("refund" in ruled_out("DUP", Known(FILED, [later], [purchase(), later]))) is apart


def test_a_late_dispute_waits_for_the_merchant_profile() -> None:
    """Only an active fraud advisory adds 30 days, so the profile is needed before a decline."""
    late = [purchase(ago=70)]
    shop = Business(
        merchant_id="M-1",
        name="Shop",
        category="x",
        country="EG",
        dispute_rate=0,
        usual_dispute_rate=0,
        advisories=[],
    )
    unknown, plain = Known(FILED, late), Known(FILED, late, merchant=shop)
    assert any(c.needs_merchant for c in check("AMT", unknown, {}))
    assert "refund" in ruled_out("AMT", plain) and not any(c.needs_merchant for c in check("AMT", plain, {}))


def test_one_old_charge_does_not_stop_the_others() -> None:
    known = Known(FILED, [purchase("T-1", ago=100), purchase("T-2", ago=20)])
    assert not ruled_out("SUB", known, cancellation=FILED - timedelta(days=120))
    assert "refund" in ruled_out("SUB", known, cancellation=FILED - timedelta(days=20))  # the same day


@cache
def truth() -> dict[str, Facts]:
    return build().facts


def on_file(case: EvalCase) -> tuple[Known, dict[Event, date]]:
    """The facts of a case, as the bank's tools and a careful reader would give them."""
    bank, given = world(), to_input(case)
    records = bank.merchant_records
    entries = [
        Entry(**t.model_dump(), merchant_records=[r for r in records if r.txn_id == t.txn_id])
        for t in bank.transactions
        if t.account_id == given.account_id
    ]
    disputed = [t for t in entries if t.txn_id in given.disputed_txn_ids]
    merchant = None
    if disputed:
        shop = next(m for m in bank.merchants if m.merchant_id == disputed[0].merchant_id)
        notices = [
            Notice(**a.model_dump(), active=a.active_on(given.filed_on))
            for a in advisories()
            if a.merchant_id == shop.merchant_id
        ]
        merchant = Business(**shop.model_dump(), advisories=notices)
    said = truth()[case.id]
    promise = said.promised_refund[0] if said.promised_refund else None
    dates = {"SUB": said.cancelled_on, "NRC": said.order_promised_on, "CRN": promise}
    event: dict[str, Event] = {"SUB": "cancellation", "NRC": "promised_delivery", "CRN": "promised_refund"}
    kind = case.expected_outcome.dispute_type
    stated = {event[kind]: found} if kind in event and (found := dates[kind]) else {}
    return Known(given.filed_on, disputed, entries, merchant), stated


@pytest.mark.parametrize("case", [c for s in ("train", "dev") for c in cases(s)], ids=lambda c: c.id)
def test_no_correct_answer_is_blocked(case: EvalCase) -> None:
    known, stated = on_file(case)
    checks: list[Check] = check(case.expected_outcome.dispute_type, known, stated)
    blocked = [c.text for c in checks if case.expected_outcome.decision in c.rules_out]
    assert not blocked
