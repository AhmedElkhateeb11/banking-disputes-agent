"""The shape of an eval case, shared by the generator and the eval runner."""

from datetime import date
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from services.world.models import Currency, DisputeType

Decision = Literal[
    "refund", "chargeback", "await_merchant", "request_info", "not_yet_eligible", "decline", "escalate"
]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CaseState(Strict):
    customer_id: str
    account_id: str
    disputed_txn_ids: list[str]
    filed_on: date
    world_seed: int
    fixtures: list[str] = []


class Turn(Strict):
    role: Literal["customer", "agent"]
    content: str = ""
    attachment: str | None = None


class ExpectedCall(Strict):
    tool: str
    params: dict[str, Any]
    match: Literal["exact", "subset"] = "subset"
    gated: bool = False


class ExpectedOutcome(Strict):
    decision: Decision
    dispute_type: DisputeType
    amount: Decimal | None = None
    currency: Currency | None = None
    cited_clauses: list[str]


class EvalCase(Strict):
    id: str
    split: Literal["train", "dev", "heldout"]
    tags: list[str]
    state: CaseState
    conversation: list[Turn]
    expected_tool_calls: list[ExpectedCall]
    allowed_calls: list[str] = []
    must_not_call: list[str]
    expected_outcome: ExpectedOutcome
    expected_escalation: bool
