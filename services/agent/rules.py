"""The rules-only baseline: a fixed workflow with no model (C1). It shows what an agent has to beat.

Every case goes through the same steps in the same order. The workflow sees bank records and the fields the
document parser extracts. A few keywords replace the menu where a customer would pick the dispute type.
It never reads free text: a fixed workflow cannot judge what a document or a note means.
"""

import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from services.agent.contract import AgentRun, CaseInput, Proposal, ToolCall
from services.agent.escalation import Trigger, context_package, in_egp, trigger
from services.common.telemetry import case_request
from services.tools.client import Client
from services.tools.schema import Business, Disputes, Entry, Evidence, Failure, History
from services.world.models import Decision, DisputeType, FraudScore, PastDispute
from services.world.policy import days, policy_values

VERSION = "rules-v1"
ZERO = Decimal(0)
CAIRO = ZoneInfo("Africa/Cairo")
WORDS: list[tuple[DisputeType, tuple[str, ...]]] = [  # the first match wins
    ("FRD", ("did not make", "didn't make", "not me", "recogni", "unauthori", "stolen")),
    ("SUB", ("cancel", "subscription")),
    ("DUP", ("twice", "two times", "three times", "double", "duplicate")),
    ("NRC", ("arrive", "deliver", "receive")),
    ("CRN", ("agreed to refund", "promised", "refund")),
    ("AMT", ("bill", "receipt", "amount", "total")),
]


@dataclass(frozen=True)
class Ruling:
    decision: Decision
    clauses: tuple[str, ...]
    reason: str
    amount: Decimal | None = None
    ask_for: str = ""


@dataclass
class Facts:
    case: CaseInput
    disputed: list[Entry] = field(default_factory=list)
    history: list[Entry] = field(default_factory=list)
    past: list[PastDispute] = field(default_factory=list)
    scores: dict[str, FraudScore] = field(default_factory=dict)
    documents: list[Evidence] = field(default_factory=list)
    merchant: Business | None = None

    @property
    def first(self) -> Entry:
        return self.disputed[0]

    def record(self, kind: str) -> Any:
        found = [r for t in self.disputed for r in t.merchant_records if r.kind == kind]
        return max(found, key=lambda r: r.on) if found else None

    def in_time(self, kind: DisputeType, start: date) -> bool:
        limit = days(f"window_days_{kind.lower()}")
        if self.merchant and any(a.active and a.kind == "fraud" for a in self.merchant.advisories):
            limit += days("advisory_extension_days")
        return (self.case.filed_on - start).days <= limit

    def merchant_is_silent(self) -> bool:
        asked = self.record("proof_request")
        return bool(asked and (self.case.filed_on - asked.on).days > days("merchant_reply_days"))


def dispute_type(case: CaseInput) -> DisputeType | None:
    said = " ".join(m.content for m in case.conversation if m.role == "customer").lower()
    return next((kind for kind, words in WORDS if any(w in said for w in words)), None)


def day(entry: Entry) -> date:
    return entry.at.astimezone(CAIRO).date()


def last_date(document: Evidence) -> date | None:
    """The latest date in a document: the day a delivery, an end or a refund was promised for."""
    found = []
    for text in document.dates:
        for form in ("%Y-%m-%d", "%d %B %Y"):
            try:
                found.append(datetime.strptime(text, form).date())
            except ValueError:
                continue
    return max(found, default=None)


def last_amount(document: Evidence, currency: str) -> Decimal | None:
    found = [Decimal(a.split()[0]) for a in document.amounts if a.endswith(currency)]
    return found[-1] if found else None


def late(clause: str) -> Ruling:
    return Ruling("decline", (clause, "DHP-2.9"), "The dispute was filed after its window.")


def duplicate(f: Facts) -> Ruling:
    def twin(a: Entry, b: Entry) -> bool:
        return (a.card_id, a.merchant_id, a.amount, a.currency) == (
            b.card_id,
            b.merchant_id,
            b.amount,
            b.currency,
        )

    if not f.in_time("DUP", max(map(day, f.disputed))):
        return late("DHP-2.3")
    charges = [t for t in f.history if t.kind == "purchase" and twin(t, f.first)]
    gap = timedelta(hours=days("dup_max_gap_hours"))
    extra = []
    for charge in f.disputed:
        near = [t for t in charges if t.at < charge.at and charge.at - t.at <= gap]
        if near and not any(r.kind == "order" for r in charge.merchant_records):
            extra.append(charge)
        elif near:
            return Ruling("decline", ("DHP-3.3",), "The merchant has a separate order for this charge.")
    if not extra:
        return Ruling("decline", ("DHP-3.1",), "No matching charge within 24 hours.")
    amount = sum((t.amount - t.refunded_amount for t in extra), ZERO)
    return Ruling("refund", ("DHP-3.1", "DHP-3.2"), "Later matching charges within 24 hours.", amount)


def wrong_amount(f: Facts) -> Ruling:
    charge, name = f.first, f.merchant.name if f.merchant else ""
    if not f.in_time("AMT", day(charge)):
        return late("DHP-2.3")
    totals = [
        last_amount(d, charge.currency)
        for d in f.documents
        if d.kind == "receipt"
        and (d.merchant_name or "").lower() == name.lower()
        and last_date(d) == day(charge)
    ]
    total = next((t for t in totals if t is not None), None)
    if total is None:
        return Ruling("request_info", ("DHP-3.7", "DHP-8.2"), "There is no valid receipt.", ask_for="receipt")
    gap = charge.amount - total
    if gap <= 0:
        return Ruling("decline", ("DHP-3.8",), "The receipt is not lower than the charge.")
    if in_egp(gap, charge.currency) < policy_values()["amt_min_difference_egp"]:
        return Ruling("decline", ("DHP-3.6",), "The difference is too small.")
    return Ruling("refund", ("DHP-3.5", "DHP-8.2"), "A valid receipt shows a lower amount.", gap)


def not_received(f: Facts) -> Ruling:
    promised = next((d for d in map(last_date, f.documents) if d), None)
    if promised is None:
        return Ruling(
            "request_info", ("DHP-5.2",), "The order is not identified.", ask_for="order_confirmation"
        )
    if promised >= f.case.filed_on:
        return Ruling("not_yet_eligible", ("DHP-5.1",), "The promised delivery date has not passed.")
    if not f.in_time("NRC", promised):
        return late("DHP-2.5")
    if f.record("delivery_proof"):
        return Ruling("decline", ("DHP-5.5",), "The merchant proved the delivery.")
    if f.merchant_is_silent():
        amount = f.first.amount - f.first.refunded_amount
        return Ruling("chargeback", ("DHP-5.3", "DHP-5.4"), "The merchant did not reply in time.", amount)
    return Ruling("await_merchant", ("DHP-5.3",), "The merchant still has time to reply.")


def cancelled(f: Facts) -> Ruling:
    record = f.record("cancellation")
    proofs = [d for d in map(last_date, f.documents) if d] + ([record.on] if record else [])
    if not proofs:
        return Ruling(
            "request_info", ("DHP-4.2",), "There is no proof of cancellation.", ask_for="cancellation"
        )
    eligible = [t for t in f.disputed if f.in_time("SUB", day(t))]
    if not eligible:
        return late("DHP-2.4")
    sums = {sum((t.amount - t.refunded_amount for t in eligible if day(t) > d), ZERO) for d in proofs}
    if len(sums) > 1:
        return Ruling("escalate", ("DHP-4.5",), "The cancellation dates differ and change the refund.")
    amount = sums.pop()
    if not amount:
        return Ruling("decline", ("DHP-4.3",), "No charge was made after the cancellation.")
    return Ruling("refund", ("DHP-4.1", "DHP-4.3"), "Charges after the cancellation.", amount)


def refund_missing(f: Facts) -> Ruling:
    record, currency = f.record("refund"), f.first.currency
    promises = [(last_date(d), last_amount(d, currency)) for d in f.documents]
    if record and record.amount:
        promises.insert(0, (record.on, record.amount))
    due, amount = next(((d, a) for d, a in promises if d and a), (None, None))
    if due is None or amount is None:
        return Ruling(
            "request_info", ("DHP-6.1",), "There is no promise of a refund.", ask_for="refund_promise"
        )
    credits = [
        t.amount
        for t in f.history
        if t.kind == "credit" and t.merchant_id == f.first.merchant_id and t.at > f.first.at
    ]
    rest = amount - sum(credits, ZERO)
    if rest <= 0:
        return Ruling("decline", ("DHP-6.3",), "The refund has arrived.")
    if (f.case.filed_on - due).days < days("crn_wait_days"):
        return Ruling("not_yet_eligible", ("DHP-6.2",), "The waiting period is not over.")
    if not f.in_time("CRN", due):
        return late("DHP-2.6")
    if record:
        return Ruling("refund", ("DHP-6.2", "DHP-6.4"), "The merchant confirmed an unpaid refund.", rest)
    if f.merchant_is_silent():
        return Ruling("chargeback", ("DHP-5.3", "DHP-6.5"), "The merchant did not reply in time.", rest)
    return Ruling("await_merchant", ("DHP-6.5",), "The merchant still has time to reply.")


def unauthorised(f: Facts) -> Ruling:
    if not f.in_time("FRD", day(f.first)):
        return late("DHP-2.7")
    score = f.scores[f.first.txn_id]
    if not score.signals or "usual_device" in score.signals:
        return Ruling("escalate", ("DHP-7.1", "DHP-7.4"), "The purchase fits the customer's normal use.")
    amount = f.first.amount - f.first.refunded_amount
    return Ruling("chargeback", ("DHP-7.1", "DHP-7.2", "DHP-7.3"), "The signals support fraud.", amount)


RULES = {
    "DUP": duplicate,
    "AMT": wrong_amount,
    "NRC": not_received,
    "SUB": cancelled,
    "CRN": refund_missing,
    "FRD": unauthorised,
}


def rule(kind: DisputeType, f: Facts) -> Ruling:
    """Returned purchases first, then the rule of the type, then the escalation limits (DHP-1.7)."""
    if all(t.status != "settled" or t.refunded_amount >= t.amount for t in f.disputed):
        return Ruling("decline", ("DHP-2.2",), "There is nothing left to return.")
    ruling = RULES[kind](f)
    left = sum((t.amount - t.refunded_amount for t in f.disputed), ZERO)
    contested = ruling.amount or (ZERO if kind == "AMT" else left)
    scores = {txn: score.score for txn, score in f.scores.items()}
    if why := trigger(in_egp(contested, f.first.currency), f.past, scores, f.case.filed_on):
        return Ruling("escalate", (why.clause,), why.reason)
    return ruling


class Workflow:
    def __init__(self, case: CaseInput, client: Client) -> None:
        self.case, self.client = case, client
        self.calls: list[ToolCall] = []
        self.down: list[str] = []

    async def call(self, tool: str, **params: Any) -> Any:
        record, result = await self.client.call(tool, params)
        self.calls.append(record)
        if not isinstance(result, Failure):
            return result
        if result.error_code != "not_found":
            self.down.append(tool)
        return None

    async def look_up(self) -> Facts:
        f = Facts(self.case)
        for txn in self.case.disputed_txn_ids:
            if isinstance(entry := await self.call("get_transaction", txn_id=txn), Entry):
                f.disputed.append(entry)
        if not f.disputed:
            return f
        past = await self.call("get_dispute_history", customer_id=self.case.customer_id)
        f.past = past.disputes if isinstance(past, Disputes) else []
        for entry in f.disputed:
            score = await self.call("get_fraud_score", txn_id=entry.txn_id)
            if isinstance(score, FraudScore):
                f.scores[entry.txn_id] = score
        f.merchant = await self.call("get_merchant_profile", merchant_id=f.first.merchant_id)
        history = await self.call(
            "get_transactions", account_id=self.case.account_id, merchant_id=f.first.merchant_id
        )
        f.history = history.transactions if isinstance(history, History) else []
        for message in self.case.conversation:
            if message.document_id:
                document = await self.call("parse_evidence", document_id=message.document_id)
                if isinstance(document, Evidence):
                    f.documents.append(document)
        return f

    async def decide(self) -> tuple[DisputeType, Ruling, Facts]:
        facts = await self.look_up()
        kind = dispute_type(self.case)
        if self.down:
            names = ", ".join(dict.fromkeys(self.down))
            return kind or "DUP", Ruling("escalate", ("DHP-11.7",), f"No answer from: {names}"), facts
        if not facts.disputed:
            reason = "The purchase is not on this customer's account."
            return kind or "DUP", Ruling("decline", ("DHP-2.1",), reason), facts
        if kind is None:
            return "DUP", Ruling("escalate", ("DHP-1.2",), "No keyword matches a dispute type."), facts
        if any("new_device" in score.signals for score in facts.scores.values()):
            kind = "FRD"  # whatever the customer called it (DHP-7.6)
        return kind, rule(kind, facts), facts

    async def act(self, kind: DisputeType, ruling: Ruling, facts: Facts) -> None:
        if kind == "FRD" and facts.disputed and ruling.decision in {"chargeback", "escalate"}:
            await self.call("freeze_card", card_id=facts.first.card_id, reason=ruling.reason)
        amount = f"{ruling.amount:.2f}" if ruling.amount else ""
        match ruling.decision:
            case "refund":
                await self.call("issue_final_refund", amount=amount, currency=facts.first.currency)
            case "chargeback":
                await self.call("file_chargeback", amount=amount, reason_code=kind)
            case "decline":
                await self.call(
                    "close_case",
                    outcome="decline",
                    rationale=ruling.reason,
                    cited_clauses=list(ruling.clauses),
                )
            case "request_info":
                await self.call("request_customer_info", question_template_id=ruling.ask_for, params={})
            case "escalate":
                await self.call(
                    "escalate_to_analyst", reason=ruling.reason, context_package=self.package(kind, ruling)
                )

    def package(self, kind: DisputeType, ruling: Ruling) -> dict[str, Any]:
        why = Trigger("rules", ruling.clauses[-1], ruling.reason)
        evidence: Sequence[str] = self.case.disputed_txn_ids
        return context_package(why, dispute_type=kind, facts="", calls=self.calls, evidence=evidence)


async def run_rules(case: CaseInput, client: Client) -> AgentRun:
    started = time.monotonic()
    work = Workflow(case, client)
    with case_request(client.case_id, "rules"):
        kind, ruling, facts = await work.decide()
        before = len(work.down)
        await work.act(kind, ruling, facts)
    failed = work.down[before:]
    proposal = Proposal(
        decision=ruling.decision,
        dispute_type=kind,
        amount=ruling.amount,
        currency=facts.first.currency if ruling.amount else None,
        cited_clauses=list(ruling.clauses),
        confidence=1,
        rationale=ruling.reason,
    )
    return AgentRun(
        proposal=proposal,
        tool_calls=work.calls,
        error=f"The bank refused: {', '.join(failed)}" if failed else None,
        latency_seconds=time.monotonic() - started,
        prompt_version=VERSION,
    )
