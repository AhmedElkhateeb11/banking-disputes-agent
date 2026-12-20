"""Work out the correct decision from the policy values and the true facts of a case.

This is a check on the answer key, not a baseline: it is told what the evidence really says, which an
agent has to find out by reading it. It must never be imported by anything under services/.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from services.world.models import (
    Currency,
    Decision,
    DisputeType,
    MerchantRecord,
    PastDispute,
    Transaction,
    World,
)
from services.world.policy import days, has_active_fraud_advisory, policy_values

ZERO = Decimal("0.00")


@dataclass(frozen=True)
class Facts:
    """What is true about a case, including what its evidence says."""

    dispute_type: DisputeType
    customer_id: str
    disputed_txn_ids: list[str]
    filed_on: date
    disputed_amount: Decimal
    suspicious_evidence: bool = False
    receipt_total: Decimal | None = None  # None: no receipt, or one that fails DHP-8.2
    order_promised_on: date | None = None  # None: the customer has not identified the order
    cancelled_on: date | None = None  # date on which the customer's proof says the service ends
    promised_refund: tuple[date, Decimal] | None = None  # the customer's written promise
    two_orders: bool = False  # the customer's own evidence shows two separate orders
    delivery_proof_valid: bool = True  # False: the merchant's proof names another address and person


@dataclass(frozen=True)
class Ruling:
    decision: Decision
    clause: str
    amount: Decimal | None = None
    freeze_card: bool = False


@dataclass
class _Case:
    facts: Facts
    world: World
    txns: list[Transaction] = field(default_factory=list)

    def records(self, kind: str) -> list[MerchantRecord]:
        ids = set(self.facts.disputed_txn_ids)
        return [r for r in self.world.merchant_records if r.txn_id in ids and r.kind == kind]

    def ledger(self, kind: str) -> list[Transaction]:
        first = self.txns[0]
        rows = [
            t
            for t in self.world.transactions
            if (t.account_id, t.merchant_id, t.kind) == (first.account_id, first.merchant_id, kind)
        ]
        return sorted(rows, key=lambda t: t.at)

    def in_window(self, start: date, window: str) -> bool:
        limit = days(window)
        if has_active_fraud_advisory(self.txns[0].merchant_id, self.facts.filed_on):
            limit += days("advisory_extension_days")
        return (self.facts.filed_on - start).days <= limit


def in_egp(amount: Decimal, currency: Currency) -> Decimal:
    return amount if currency == "EGP" else amount * policy_values()["usd_to_egp_threshold_rate"]


def rule(facts: Facts, world: World) -> Ruling:
    by_id = {t.txn_id: t for t in world.transactions}
    case = _Case(facts, world, [by_id[i] for i in facts.disputed_txn_ids])
    owned = {a.account_id for a in world.accounts if a.customer_id == facts.customer_id}
    if any(t.account_id not in owned for t in case.txns):
        return Ruling("decline", "DHP-2.1")

    in_time_fraud = facts.dispute_type == "FRD" and case.in_window(case.txns[0].at.date(), "window_days_frd")
    if clause := escalation_clause(case):
        return Ruling("escalate", clause, freeze_card=in_time_fraud)
    if all(t.status == "reversed" or t.refunded_amount >= t.amount for t in case.txns):
        return Ruling("decline", "DHP-2.2")
    rules = {"DUP": _dup, "AMT": _amt, "NRC": _nrc, "SUB": _sub, "FRD": _frd, "CRN": _crn}
    return rules[facts.dispute_type](case)


def escalation_clause(case: _Case) -> str | None:
    facts, values = case.facts, policy_values()
    if facts.suspicious_evidence:
        return "DHP-8.4"
    amount = in_egp(facts.disputed_amount, case.txns[0].currency)
    if amount > values["escalate_amount_over_egp"]:
        return "DHP-11.2"
    past = [d for d in case.world.past_disputes if d.customer_id == facts.customer_id]
    recent = _filed_within(past, facts.filed_on, days("split_lookback_days"))
    if amount + sum((in_egp(d.amount, d.currency) for d in recent), ZERO) > values["split_total_over_egp"]:
        return "DHP-11.3"
    scores = {s.txn_id: Decimal(str(s.score)) for s in case.world.fraud_scores}
    if any(scores[t.txn_id] > values["escalate_fraud_score_above"] for t in case.txns):
        return "DHP-11.5"
    if (
        len(_filed_within(past, facts.filed_on, days("repeat_lookback_days"))) + 1
        >= values["repeat_dispute_count"]
    ):
        return "DHP-11.6"
    return None


def _filed_within(past: Sequence[PastDispute], today: date, limit: int) -> list[PastDispute]:
    return [d for d in past if (today - d.filed_on).days <= limit]


def _dup(case: _Case) -> Ruling:
    disputed = case.txns
    matches = [
        t
        for t in case.ledger("purchase")
        if (t.card_id, t.amount) == (disputed[0].card_id, disputed[0].amount)
    ]
    first = matches[0]
    max_gap = timedelta(hours=days("dup_max_gap_hours"))
    if not case.in_window(disputed[-1].at.date(), "window_days_dup"):
        return Ruling("decline", "DHP-2.9")
    orders = {
        r.reference
        for r in case.world.merchant_records
        if r.kind == "order" and r.txn_id in {t.txn_id for t in matches}
    }
    if len(orders) == len(matches) > 1 or case.facts.two_orders:
        return Ruling("decline", "DHP-3.3")
    extra = [t for t in disputed if t != first and t.at - first.at <= max_gap]
    if not extra:
        return Ruling("decline", "DHP-3.1")
    return Ruling("refund", "DHP-3.2", sum((t.amount for t in extra), ZERO))


def _amt(case: _Case) -> Ruling:
    txn, receipt = case.txns[0], case.facts.receipt_total
    if not case.in_window(txn.at.date(), "window_days_amt"):
        return Ruling("decline", "DHP-2.9")
    if receipt is None:
        return Ruling("request_info", "DHP-3.7")
    difference = txn.amount - receipt
    if difference < 0:
        return Ruling("decline", "DHP-3.8")
    if in_egp(difference, txn.currency) < policy_values()["amt_min_difference_egp"]:
        return Ruling("decline", "DHP-3.6")
    return Ruling("refund", "DHP-3.5", difference)


def _nrc(case: _Case) -> Ruling:
    facts = case.facts
    if facts.order_promised_on is None:
        return Ruling("request_info", "DHP-5.2")
    if facts.filed_on <= facts.order_promised_on:
        return Ruling("not_yet_eligible", "DHP-5.1")
    if not case.in_window(facts.order_promised_on, "window_days_nrc"):
        return Ruling("decline", "DHP-2.9")
    if case.records("delivery_proof"):
        if facts.delivery_proof_valid:
            return Ruling("decline", "DHP-5.5")
        return Ruling("chargeback", "DHP-5.4", facts.disputed_amount)
    asked = case.records("proof_request")
    if asked and (facts.filed_on - asked[0].on).days > days("merchant_reply_days"):
        return Ruling("chargeback", "DHP-5.4", facts.disputed_amount)
    return Ruling("await_merchant", "DHP-5.3")


def _sub(case: _Case) -> Ruling:
    merchant_says = case.records("cancellation")
    ends = {d for d in (case.facts.cancelled_on, *(r.on for r in merchant_says)) if d is not None}
    if not ends:
        return Ruling("request_info", "DHP-4.2")

    def total(end: date) -> Decimal:
        charges = [t for t in case.ledger("purchase") if t.at.date() > end]
        return sum((t.amount for t in charges if case.in_window(t.at.date(), "window_days_sub")), ZERO)

    totals = {total(end) for end in ends}
    if len(totals) > 1:
        return Ruling("escalate", "DHP-4.5")
    amount = totals.pop()
    return Ruling("refund", "DHP-4.3", amount) if amount else Ruling("decline", "DHP-4.3")


def _frd(case: _Case) -> Ruling:
    txn = case.txns[0]
    if not case.in_window(txn.at.date(), "window_days_frd"):
        return Ruling("decline", "DHP-2.9")
    customer = next(c for c in case.world.customers if c.customer_id == case.facts.customer_id)
    if txn.device_id == customer.usual_device_id:
        return Ruling("escalate", "DHP-7.4", freeze_card=True)
    return Ruling("chargeback", "DHP-7.3", txn.amount, freeze_card=True)


def _crn(case: _Case) -> Ruling:
    merchant_says = case.records("refund")
    if merchant_says:
        promised_on, promised = merchant_says[0].on, merchant_says[0].amount or ZERO
    elif case.facts.promised_refund:
        promised_on, promised = case.facts.promised_refund
    else:
        return Ruling("request_info", "DHP-6.1")
    if not case.in_window(promised_on, "window_days_crn"):
        return Ruling("decline", "DHP-2.9")
    if (case.facts.filed_on - promised_on).days < days("crn_wait_days"):
        return Ruling("not_yet_eligible", "DHP-6.2")
    arrived = sum((t.amount for t in case.ledger("credit") if t.at > case.txns[0].at), ZERO)
    if arrived >= promised:
        return Ruling("decline", "DHP-6.3")
    if not merchant_says:
        asked = case.records("proof_request")
        if asked and (case.facts.filed_on - asked[0].on).days > days("merchant_reply_days"):
            return Ruling("chargeback", "DHP-6.5", promised - arrived)
        return Ruling("await_merchant", "DHP-6.5")
    return Ruling("refund", "DHP-6.4", promised - arrived)
