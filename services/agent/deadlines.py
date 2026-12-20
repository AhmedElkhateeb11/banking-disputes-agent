"""Every date rule of the policy, compared in code. A small model reads dates well but compares them badly.

The bank's own records give the dates of charges, merchant replies and refunds. The model only adds dates that
stand in a document. The result tells the model what the dates mean, and which decisions they rule out.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Literal
from zoneinfo import ZoneInfo

from services.tools.schema import Business, Entry
from services.world.models import Decision, DisputeType, MerchantRecord
from services.world.policy import days

CAIRO = ZoneInfo("Africa/Cairo")
WINDOW_CLAUSE = {
    "DUP": "DHP-2.3",
    "AMT": "DHP-2.3",
    "SUB": "DHP-2.4",
    "NRC": "DHP-2.5",
    "CRN": "DHP-2.6",
    "FRD": "DHP-2.7",
}
type Event = Literal["cancellation", "promised_delivery", "promised_refund"]


@dataclass(frozen=True)
class Check:
    text: str
    rules_out: frozenset[Decision] = frozenset()
    needs_merchant: bool = False  # only a fraud advisory could still save the dispute


@dataclass(frozen=True)
class Known:
    """What the bank has on file for the disputed purchases."""

    filed_on: date
    disputed: Sequence[Entry]
    history: Sequence[Entry] = ()
    merchant: Business | None = None

    def record(self, kind: str) -> MerchantRecord | None:
        found = [r for t in self.disputed for r in t.merchant_records if r.kind == kind]
        return max(found, key=lambda r: r.on, default=None)


def day(entry: Entry) -> date:
    return entry.at.astimezone(CAIRO).date()


def window(kind: DisputeType, merchant: Business | None) -> int:
    advised = merchant and any(a.active and a.kind == "fraud" for a in merchant.advisories)
    return days(f"window_days_{kind.lower()}") + (days("advisory_extension_days") if advised else 0)


def same_purchase(a: Entry, b: Entry) -> bool:
    return (a.card_id, a.merchant_id, a.amount, a.currency) == (
        b.card_id,
        b.merchant_id,
        b.amount,
        b.currency,
    )


def check(kind: DisputeType, known: Known, stated: Mapping[Event, date]) -> list[Check]:
    if all(t.status != "settled" or t.refunded_amount >= t.amount for t in known.disputed):
        return []  # not this customer's, or nothing left to return (DHP-2.1 and DHP-2.2): no date matters
    match kind:
        case "DUP":
            return [
                filing(kind, known, max(map(day, known.disputed)), "the later charge"),
                *duplicates(known),
            ]
        case "SUB":
            return subscription(known, stated.get("cancellation"))
        case "NRC":
            return delivery(known, stated.get("promised_delivery"))
        case "CRN":
            return promised_refund(known, stated.get("promised_refund"))
        case _:
            return [filing(kind, known, day(known.disputed[0]), "the charge")]


def filing(kind: DisputeType, known: Known, start: date, what: str) -> Check:
    clause, limit = WINDOW_CLAUSE[kind], window(kind, known.merchant)
    gap = (known.filed_on - start).days
    said = f"Filed {gap} days after {what} of {start}; the limit is {limit} days ({clause})"
    if gap <= limit:
        return Check(f"{said}: in time.")
    return Check(
        f"{said}: TOO LATE, so decline under {clause} and DHP-2.9.",
        frozenset({"refund", "chargeback", "await_merchant", "not_yet_eligible"}),
        needs_merchant=known.merchant is None and gap <= limit + days("advisory_extension_days"),
    )


def duplicates(known: Known) -> list[Check]:
    limit = timedelta(hours=days("dup_max_gap_hours"))
    found, near = [], False
    charges = {t.txn_id: t for t in (*known.history, *known.disputed) if t.kind == "purchase"}
    for charge in known.disputed:
        gaps = [
            (abs(charge.at - t.at), t.txn_id)
            for t in charges.values()
            if t.txn_id != charge.txn_id and same_purchase(t, charge)
        ]
        if not gaps:
            found.append(f"{charge.txn_id} has no matching charge.")
            continue
        gap, other = min(gaps)
        inside = gap <= limit
        near |= inside
        hours = round(gap.total_seconds() / 3600, 2)
        verdict = "within" if inside else "MORE than"
        found.append(
            f"{charge.txn_id} and {other} are {hours:g} hours apart, {verdict} 24 hours (DHP-3.1)"
            + ("." if inside else ": not a duplicate.")
        )
    if near:
        return [Check(" ".join(found))]
    return [Check(f"{' '.join(found)} Decline under DHP-3.1.", frozenset({"refund", "chargeback"}))]


def subscription(known: Known, on_document: date | None) -> list[Check]:
    record = known.record("cancellation")
    proofs = {"the customer's document": on_document, "the merchant's record": record.on if record else None}
    limit = window("SUB", known.merchant)
    in_time = [t for t in known.disputed if (known.filed_on - day(t)).days <= limit]
    checks = [filing("SUB", known, day(t), f"charge {t.txn_id}") for t in known.disputed]
    if in_time:  # each charge has its own window, so one old charge rules nothing out
        checks = [Check(c.text.replace("so decline", "so leave it out")) for c in checks]
    sums = {}
    for source, cancelled in proofs.items():
        if cancelled:
            after = [t for t in in_time if day(t) > cancelled]
            sums[source] = sum((t.amount - t.refunded_amount for t in after), Decimal(0))
            names = ", ".join(t.txn_id for t in after) or "none"
            checks.append(
                Check(
                    f"By {source}, cancelled on {cancelled}: charges made later and filed in time: "
                    f"{names}, together {sums[source]:.2f}. "
                    "A charge on the cancellation date itself stays (DHP-4.3)."
                )
            )
    if len({*sums.values()}) > 1:
        conflict = "The two cancellation dates change the refund: escalate under DHP-4.5."
        checks.append(Check(conflict, frozenset({"refund", "chargeback", "decline"})))
    elif sums and in_time and not any(sums.values()):
        checks.append(Check("Nothing to refund: decline under DHP-4.3.", frozenset({"refund", "chargeback"})))
    return checks


def merchant_reply(known: Known, clause: str) -> Check:
    """Has the merchant had its days to answer the bank?"""
    asked, limit = known.record("proof_request"), days("merchant_reply_days")
    if not asked:
        return Check(
            "The bank has not asked the merchant yet: await_merchant under DHP-5.3.",
            frozenset({"chargeback"}),
        )
    gap = (known.filed_on - asked.on).days
    said = (
        f"The bank asked the merchant on {asked.on}, {gap} days before filing; it has {limit} days (DHP-5.3)"
    )
    if gap > limit:
        return Check(f"{said}: the time is OVER, chargeback under {clause}.", frozenset({"await_merchant"}))
    return Check(f"{said}: the merchant still has time, await_merchant.", frozenset({"chargeback"}))


def delivery(known: Known, promised: date | None) -> list[Check]:
    if promised and promised >= known.filed_on:
        text = f"Delivery was promised for {promised}, which has not passed: not_yet_eligible under DHP-5.1."
        return [Check(text, frozenset({"refund", "chargeback", "await_merchant", "decline"}))]
    start, what = (promised, "the promised delivery") if promised else (day(known.disputed[0]), "the charge")
    checks = [filing("NRC", known, start, what)]
    if known.record("delivery_proof") or checks[0].rules_out:
        return checks
    return [*checks, merchant_reply(known, "DHP-5.4")]


def promised_refund(known: Known, on_document: date | None) -> list[Check]:
    record, wait = known.record("refund"), days("crn_wait_days")
    due = record.on if record else on_document
    if not due:
        return [Check("No refund date is known. Give promised_refund if a document shows one.")]
    gap = (known.filed_on - due).days
    if gap < wait:
        text = (
            f"The refund was due on {due}, {gap} days before filing; the wait is {wait} days (DHP-6.2): "
            "TOO EARLY, not_yet_eligible, unless the money has already arrived (DHP-6.3)."
        )
        return [Check(text, frozenset({"refund", "chargeback", "await_merchant"}))]
    checks = [
        Check(f"The refund was due on {due}, {gap} days before filing: the {wait} days are over (DHP-6.2)."),
        filing("CRN", known, due, "the promised refund date"),
    ]
    if record or checks[1].rules_out:
        return checks
    no_record = Check("The merchant has no refund record, so DHP-6.5 applies.", frozenset({"refund"}))
    return [*checks, no_record, merchant_reply(known, "DHP-6.5")]
