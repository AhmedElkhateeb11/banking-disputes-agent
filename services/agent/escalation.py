"""The rules that send a case to an analyst. Code applies them, so a model cannot talk its way past them."""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from functools import cache
from pathlib import Path
from typing import Any

import yaml

from services.agent.contract import Proposal, ToolCall
from services.world.models import PastDispute
from services.world.policy import policy_values

CONFIG = Path(__file__).resolve().parents[2] / "config" / "escalation.yaml"
# Our limit: (the policy's limit, which direction is stricter).
POLICY = {
    "amount_egp": ("escalate_amount_over_egp", "lower"),
    "split_total_egp": ("split_total_over_egp", "lower"),
    "split_days": ("split_lookback_days", "higher"),
    "confidence": ("escalate_confidence_below", "higher"),
    "fraud_score": ("escalate_fraud_score_above", "lower"),
    "repeat_disputes": ("repeat_dispute_count", "lower"),
    "repeat_days": ("repeat_lookback_days", "higher"),
}


def checked(raw: Mapping[str, Any]) -> dict[str, Decimal]:
    if raw.keys() != POLICY.keys():
        raise ValueError(f"escalation.yaml needs exactly these limits: {', '.join(POLICY)}")
    found = {name: Decimal(str(value)) for name, value in raw.items()}
    for name, (policy_name, stricter) in POLICY.items():
        allowed = policy_values()[policy_name]
        if found[name] < 0 or (found[name] > allowed if stricter == "lower" else found[name] < allowed):
            raise ValueError(f"{name} may not be looser than the policy ({allowed})")
    return found


@cache
def limits() -> dict[str, Decimal]:
    return checked(yaml.safe_load(CONFIG.read_text(encoding="utf-8"))["limits"])


def in_egp(amount: Decimal, currency: str) -> Decimal:
    """For comparing with limits only (DHP-1.6)."""
    return amount * (policy_values()["usd_to_egp_threshold_rate"] if currency == "USD" else 1)


def over_limit(amount: Decimal, currency: str) -> bool:
    return in_egp(amount, currency) > limits()["amount_egp"]


@dataclass(frozen=True)
class Trigger:
    kind: str  # a fixed word, so it can be a label in the dashboards
    clause: str
    reason: str


def trigger(
    amount_egp: Decimal, past: Sequence[PastDispute], scores: Mapping[str, float], filed_on: date
) -> Trigger | None:
    """The first rule that applies, in the policy's order."""
    limit = limits()
    if amount_egp > limit["amount_egp"]:
        reason = f"The disputed amount, {amount_egp:.2f} EGP, is over {limit['amount_egp']} EGP."
        return Trigger("high_value", "DHP-11.2", reason)

    def since(days: Decimal) -> list[PastDispute]:
        return [d for d in past if (filed_on - d.filed_on).days <= days]

    total = amount_egp + sum((in_egp(d.amount, d.currency) for d in since(limit["split_days"])), Decimal(0))
    if total > limit["split_total_egp"]:
        reason = (
            f"Disputes of the last {limit['split_days']} days, including this one, total {total:.2f} EGP. "
            f"The limit is {limit['split_total_egp']} EGP."
        )
        return Trigger("split_claims", "DHP-11.3", reason)
    for txn, score in scores.items():
        if Decimal(str(score)) > limit["fraud_score"]:
            return Trigger("fraud_score", "DHP-11.5", f"The fraud score of {txn} is {score}.")
    count = len(since(limit["repeat_days"])) + 1
    if count >= limit["repeat_disputes"]:
        reason = f"This is dispute number {count} of this customer in {limit['repeat_days']} days."
        return Trigger("repeat_disputes", "DHP-11.6", reason)
    return None


def doubt(proposal: Proposal) -> Trigger | None:
    if Decimal(str(proposal.confidence)) >= limits()["confidence"]:
        return None
    reason = f"The agent's confidence is {proposal.confidence}, below {limits()['confidence']}."
    return Trigger("low_confidence", "DHP-11.4", reason)


def clip(text: str) -> str:
    return text if len(text) <= 1000 else text[:1000] + " [cut]"


def wanted(proposal: Proposal | None, attempted: ToolCall | None) -> str | None:
    """What the agent would have done, so the analyst does not start from nothing."""
    if proposal:
        money = f" {proposal.amount} {proposal.currency}" if proposal.amount else ""
        return clip(f"{proposal.decision}{money} as {proposal.dispute_type}: {proposal.rationale}")
    if attempted:
        values = ", ".join(f"{name} {value}" for name, value in attempted.params.items())
        return clip(f"The agent was about to call {attempted.tool} ({values}).")
    return None


def context_package(
    why: Trigger,
    *,
    dispute_type: str,
    facts: str,
    calls: Sequence[ToolCall],
    evidence: Sequence[str],
    proposal: Proposal | None = None,
    attempted: ToolCall | None = None,
    incomplete: str | None = None,
) -> dict[str, Any]:
    """Everything DHP-11.8 asks for. The same shape as the `escalate_to_analyst` tool expects."""
    chosen = [call for call in calls if not call.automatic or call.error_code]
    done = [f"{call.tool}: {call.error_code or call.status.replace('_', ' ')}" for call in chosen]
    cited = [why.clause, *(proposal.cited_clauses if proposal else [])]
    valid = [c for c in dict.fromkeys(cited) if re.fullmatch(r"[A-Z]{2,8}-\d{1,3}\.\d{1,3}", c)]
    package = {
        "summary": clip(f"{dispute_type} dispute. {why.reason}"),
        "findings": [clip(text) for text in (facts, *done) if text.strip()][:20],
        "evidence_links": list(evidence)[:20],
        "cited_clauses": valid[:32],
        "confidence": proposal.confidence if proposal else None,
        "recommendation": wanted(proposal, attempted),
        "incomplete": clip(incomplete) if incomplete else None,
    }
    return {name: value for name, value in package.items() if value is not None}
