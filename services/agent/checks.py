"""Sums, dates and consistency, done in code because a small model gets them wrong.

`work_out` is a calculator the model must use before it acts. Which dispute type it is, which amounts count
and what a document says is still the model's judgement. The date rules are in `deadlines.py`.
"""

from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field

from services.agent.contract import CaseInput, Proposal, ToolCall
from services.agent.deadlines import Check, Event
from services.agent.escalation import in_egp, over_limit
from services.tools.schema import Amount
from services.world.models import Currency, DisputeType

Day = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]
PAYS = {"refund": "issue_final_refund", "chargeback": "file_chargeback"}
NEEDS = PAYS | {
    "decline": "close_case",
    "request_info": "request_customer_info",
    "escalate": "escalate_to_analyst",
}


class KeyDate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event: Event
    day: Day


class WorkOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dispute_type: DisputeType = Field(description="The real type, from the facts")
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
        description="Only dates written in the customer's documents or messages: when a subscription ends, "
        "when a delivery was promised, when a refund was promised. The bank's own dates are already known",
        max_length=3,
    )

    def stated(self) -> dict[Event, date]:
        return {item.event: date.fromisoformat(item.day) for item in self.dates}


def not_theirs(case: CaseInput, calls: Sequence[ToolCall]) -> bool:
    """None of the disputed transactions is on this customer's accounts: nothing to investigate."""
    unknown = {
        c.params.get("txn_id") for c in calls if c.tool == "get_transaction" and c.error_code == "not_found"
    }
    return unknown >= set(case.disputed_txn_ids)


def missing_lookups(case: CaseInput, calls: Sequence[ToolCall]) -> list[str]:
    """Lookups every case needs. Only an answer from the bank counts, and "no such record" is one."""
    if not_theirs(case, calls):
        return []
    answered = [call for call in calls if call.error_code in {None, "not_found"}]
    needed = [("get_dispute_history", {"customer_id": case.customer_id})]
    needed += [("get_fraud_score", {"txn_id": txn}) for txn in case.disputed_txn_ids]
    needed += [("parse_evidence", {"document_id": m.document_id}) for m in case.conversation if m.document_id]
    missing = [
        f"{tool}({', '.join(params.values())})"
        for tool, params in needed
        if not any(call.tool == tool and call.params == params for call in answered)
    ]
    if not any(call.tool == "get_transactions" and call.status == "ok" for call in calls):
        missing.append("get_transactions")
    return missing


def work_out(request: WorkOut, deadlines: Sequence[Check]) -> dict[str, Any]:
    total = sum(map(Decimal, request.add), Decimal(0)) - sum(map(Decimal, request.subtract), Decimal(0))
    return {
        "disputed_amount": f"{total:.2f}",
        "in_egp": f"{in_egp(total, request.currency):.2f}",
        "over_escalation_limit": over_limit(total, request.currency),
        "deadlines": [item.text for item in deadlines],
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
            return (
                f"`amount` or `currency` is missing or differs from the payment you proposed ({paid[-1]}). "
                "Send the same decision again, with every other field, and set both."
            )
    return None
