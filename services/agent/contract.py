"""What goes into an agent and what comes out. Every agent version, and the rules baseline, uses this."""

from collections.abc import Callable
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from services.world.models import Currency, Decision, DisputeType


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Message(Contract):
    role: Literal["customer", "agent"]
    content: str = ""
    document_id: str | None = None


# What the agent may do alone (DHP-10.1): L0 nothing, L1 reversible actions, L2 also batch approval.
type Autonomy = Literal["L0", "L1", "L2"]


class CaseInput(Contract):
    """Everything the agent is told at the start. It never contains labels, tags or expected answers."""

    case_id: str
    customer_id: str
    account_id: str
    disputed_txn_ids: list[str]
    filed_on: date
    conversation: list[Message]


class ToolCall(Contract):
    """One call the agent decided to make. Automatic retries raise `attempts`, not the number of calls."""

    tool: str
    params: dict[str, Any]
    status: Literal["ok", "error", "pending_approval"] = "ok"
    error_code: str | None = None
    approval_id: str | None = None
    attempts: int = Field(default=1, ge=1)
    automatic: bool = False  # made by code for every case, so it says nothing about the agent's choices


class Proposal(Contract):
    decision: Decision
    dispute_type: DisputeType
    amount: Decimal | None = None
    currency: Currency | None = None
    cited_clauses: list[str] = []
    confidence: float = Field(ge=0, le=1)
    rationale: str = ""


class Reflection(Contract):
    """One round of Reflexion: what a check refused, and what the agent wrote about its own mistake."""

    trigger: Literal["low_confidence", "policy_contradiction", "failed_validation", "clause_not_retrieved"]
    problem: str
    lesson: str


class AgentRun(Contract):
    proposal: Proposal | None  # None when the agent failed before reaching a decision
    plan: list[str] = []
    tool_calls: list[ToolCall] = []
    reflections: list[Reflection] = []
    error: str | None = None
    latency_seconds: float | None = Field(default=None, ge=0)  # original latency when replayed
    replayed: bool = False
    input_tokens: int = 0
    output_tokens: int = 0
    cost: float = 0
    model: str = "none"
    prompt_version: str = "none"


# The second argument is the run index, which keeps repeated runs independent in the response cache.
Agent = Callable[[CaseInput, int], AgentRun]
