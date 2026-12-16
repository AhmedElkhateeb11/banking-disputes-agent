"""Sums, dates and consistency, done in code because a small model gets them wrong.

`work_out` is a calculator the model must use before it acts. It knows the limits, not the answers:
which amounts, dates and rules matter is still the model's judgement.
"""

from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field

from services.agent.contract import CaseInput, Proposal, ToolCall
from services.tools.schema import Amount
from services.world.models import Currency
from services.world.policy import policy_values

Day = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]
PAYS = {"refund": "issue_final_refund", "chargeback": "file_chargeback"}
NEEDS = PAYS | {
    "decline": "close_case",
    "request_info": "request_customer_info",
    "escalate": "escalate_to_analyst",
}


class KeyDate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    what: str = Field(description="What happened or was promised on this date")
    day: Day


class WorkOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    facts: str = Field(
        description="Ownership, status, missing documents, escalation limits and the rule for this type, "
        "each with the fact that settles it. At most 120 words."
    )
    add: list[Amount] = Field(
        description="Amounts that make up the disputed amount. For a duplicate, only the later charge. "
        "0.00 if the transaction was not found",
        min_length=1,
        max_length=20,
    )
    subtract: list[Amount] = Field(description="Amounts to take off, such as a receipt total", max_length=20)
    currency: Currency
    dates: list[KeyDate] = Field(
        description="Every date that a window or deadline depends on: charges, promised dates, "
        "cancellations, and the day the bank asked the merchant",
        max_length=10,
    )


def in_egp(amount: Decimal, currency: str) -> Decimal:
    """For comparing with limits only (DHP-1.6)."""
    return amount * (policy_values()["usd_to_egp_threshold_rate"] if currency == "USD" else 1)


def over_limit(amount: Decimal, currency: str) -> bool:
    return in_egp(amount, currency) > policy_values()["escalate_amount_over_egp"]


def missing_lookups(case: CaseInput, calls: Sequence[ToolCall]) -> list[str]:
    """Lookups every case needs. A failed one counts as done: the agent must then judge without it."""
    made = {(call.tool, *call.params.values()) for call in calls if call.tool != "get_transactions"}
    if any(c.tool == "get_transaction" and c.error_code == "not_found" for c in calls):
        return []  # not this customer's transaction, so there is nothing to investigate
    needed = [("get_dispute_history", case.customer_id)]
    needed += [("get_fraud_score", txn) for txn in case.disputed_txn_ids]
    needed += [("parse_evidence", m.document_id) for m in case.conversation if m.document_id]
    missing = [f"{tool}({value})" for tool, value in needed if (tool, value) not in made]
    if not any(call.tool == "get_transactions" for call in calls):
        missing.append("get_transactions")
    return missing


def work_out(request: WorkOut, filed_on: date) -> dict[str, Any]:
    total = sum(map(Decimal, request.add), Decimal(0)) - sum(map(Decimal, request.subtract), Decimal(0))
    days = []
    for item in request.dates:
        gap = (filed_on - date.fromisoformat(item.day)).days
        when = f"{gap} days before filing" if gap >= 0 else f"{-gap} days AFTER filing, not reached yet"
        days.append({"what": item.what, "day": item.day, "result": when})
    return {
        "disputed_amount": f"{total:.2f}",
        "in_egp": f"{in_egp(total, request.currency):.2f}",
        "over_escalation_limit": over_limit(total, request.currency),
        "dates": days,
    }


def mismatch(proposal: Proposal, calls: Sequence[ToolCall]) -> str | None:
    """Why this decision does not match the actions taken, or None if it does."""
    taken = [call for call in calls if call.status != "error"]
    needed = [NEEDS[proposal.decision]] if proposal.decision in NEEDS else []
    if proposal.dispute_type == "FRD" and proposal.decision == "chargeback":
        needed.append("freeze_card")
    missing = [tool for tool in needed if tool not in {call.tool for call in taken}]
    if missing:
        return f"The decision '{proposal.decision}' needs {' and '.join(missing)} first."
    if proposal.decision in PAYS:
        paid = [Decimal(c.params["amount"]) for c in taken if c.tool == PAYS[proposal.decision]]
        if proposal.amount not in paid or proposal.currency is None:
            return f"Give the amount you proposed ({paid[-1]}) and its currency."
    return None
