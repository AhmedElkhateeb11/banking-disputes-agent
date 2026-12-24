"""One catalogue drives discovery, authorization and validation on both ends."""

from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from services.world.models import (
    Currency,
    DisputeType,
    FraudScore,
    Merchant,
    MerchantRecord,
    PastDispute,
    Transaction,
)
from services.world.policy import Advisory

type Role = Literal["investigator", "auditor", "executor", "router", "single", "analyst"]
type Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")]
type Text = Annotated[str, Field(min_length=1, max_length=1024, pattern=r"\S")]
type Amount = Annotated[str, Field(pattern=r"^(0|[1-9][0-9]{0,11})(\.[0-9]{1,2})?$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_max_length=8192)


class PolicyQuery(Strict):
    model_config = ConfigDict(str_strip_whitespace=True)
    query: str = Field(min_length=1, max_length=500)
    k: int = Field(default=5, ge=1, le=10)


class PolicyHit(Strict):
    clause_id: str
    text: str
    score: float
    source: str


class PolicyHits(Strict):
    hits: list[PolicyHit]


class CustomerQuery(Strict):
    customer_id: Identifier


class TransactionQuery(Strict):
    txn_id: Identifier


class HistoryQuery(Strict):
    account_id: Identifier
    merchant_id: Identifier | None = None
    date_from: str | None = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    date_to: str | None = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$")

    @field_validator("date_from", "date_to")
    @classmethod
    def valid_day(cls, value: str | None) -> str | None:
        if value:
            date.fromisoformat(value)
        return value


class MerchantQuery(Strict):
    merchant_id: Identifier


class EvidenceQuery(Strict):
    document_id: Identifier


QUESTIONS = {
    "receipt": "Please provide the receipt so we can compare the total with the charge.",
    "cancellation": "Please provide the cancellation confirmation so we can check the effective date.",
    "order_confirmation": "Please provide the order confirmation so we can verify the delivery date.",
    "refund_promise": "Please provide the written refund promise so we can verify its amount and date.",
}


class Question(Strict):
    question_template_id: Literal["receipt", "cancellation", "order_confirmation", "refund_promise"]
    params: Strict


class Payment(Strict):
    amount: Amount

    @field_validator("amount")
    @classmethod
    def positive(cls, value: str) -> str:
        if Decimal(value) <= 0:
            raise ValueError("Positive amount required")
        return value


class Credit(Payment):
    currency: Currency


class Chargeback(Payment):
    reason_code: DisputeType


class Freeze(Strict):
    card_id: Identifier
    reason: Text


Outcome = Literal["refund", "chargeback", "decline", "not_yet_eligible"]
CLAUSE_PATTERN = r"^(DHP|SOP-[A-Z]{3}|FPB)-[\d.]+$"


class Close(Strict):
    outcome: Outcome
    rationale: Text
    cited_clauses: list[Annotated[str, Field(pattern=r"^[A-Z]{2,8}-\d{1,3}\.\d{1,3}$")]] = Field(
        min_length=1, max_length=32
    )


class Context(Strict):
    summary: Text
    findings: list[Text] = Field(default_factory=list, max_length=20)
    evidence_links: list[Identifier] = Field(default_factory=list, max_length=20)
    cited_clauses: list[Identifier | Annotated[str, Field(pattern=r"^[A-Z]+-\d+\.\d+$", max_length=32)]] = (
        Field(default_factory=list, max_length=32)
    )
    confidence: float | None = Field(None, ge=0, le=1)
    recommendation: Text | None = None
    incomplete: Text | None = None


class Escalate(Strict):
    reason: Text
    context_package: Context


class MaskedCard(Strict):
    card_id: Identifier
    last_four: str = Field(pattern=r"^[0-9]{4}$")
    status: Literal["active", "frozen"]


class MaskedAccount(Strict):
    account_id: Identifier
    iban_last_four: str = Field(pattern=r"^[0-9]{4}$")
    currency: Currency
    cards: list[MaskedCard]


class Profile(CustomerQuery):
    name: str
    city: str
    usual_device_id: str
    accounts: list[MaskedAccount]


class Entry(Transaction):
    merchant_records: list[MerchantRecord]


class History(Strict):
    transactions: list[Entry]
    truncated: bool


class Notice(Advisory):
    active: bool


class Business(Merchant):
    advisories: list[Notice]


class Disputes(Strict):
    disputes: list[PastDispute]


class MemoryItem(Strict):
    case_id: Identifier
    dispute_type: DisputeType | None
    outcome: Outcome
    amount: Decimal
    currency: Currency
    cited_clauses: list[Annotated[str, Field(pattern=CLAUSE_PATTERN)]]
    closed_on: date


class CustomerMemory(Strict):
    items: list[MemoryItem] = Field(max_length=20)


class Evidence(Strict):
    kind: str
    dates: list[str]
    amounts: list[str]
    merchant_name: str | None
    references: list[str]
    untrusted_content: str
    truncated: bool


class Proposal(Strict):
    proposal_id: Identifier
    tool: Identifier
    params: dict[str, object]
    executed: bool


class State(Strict):
    case_id: Identifier
    customer_id: Identifier
    account_id: Identifier
    filed_on: date
    disputed_txn_ids: list[Identifier]
    disputed_amount: Decimal
    status: str
    findings: list[dict[str, object]]
    proposed_actions: list[Proposal]


class Pending(Strict):
    status: Literal["pending_approval"] = "pending_approval"
    proposal_id: Identifier


class Applied(Strict):
    status: Literal["ok"] = "ok"
    approval_id: Identifier | None = None
    question: str | None = None
    credit_absorbed: Amount = "0.00"
    credit_reversed: Amount = "0.00"


class Code(StrEnum):
    INVALID = "invalid_parameters"
    DENIED = "forbidden"
    MISSING = "not_found"
    LIMIT = "limit_exceeded"
    APPROVAL = "invalid_approval"
    CONFLICT = "idempotency_conflict"
    GUARD = "guard_blocked"  # what the agent wrote broke an output guard (services/guards/output.py)
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"
    MALFORMED = "invalid_response"


class Failure(Strict):
    error_code: Code
    message: str
    retryable: bool
    details: dict[str, str]


def failure(code: Code) -> Failure:
    return Failure(
        error_code=code,
        message=code.value.replace("_", " ").capitalize(),
        retryable=code in {Code.UNAVAILABLE, Code.TIMEOUT},
        details={},
    )


type Result = (
    Profile
    | History
    | Entry
    | Business
    | Disputes
    | CustomerMemory
    | FraudScore
    | Evidence
    | PolicyHits
    | State
    | Applied
    | Pending
    | Failure
)

READS: dict[str, tuple[type[Strict], type[BaseModel]]] = {
    "get_customer_profile": (CustomerQuery, Profile),
    "get_transactions": (HistoryQuery, History),
    "get_transaction": (TransactionQuery, Entry),
    "get_merchant_profile": (MerchantQuery, Business),
    "get_dispute_history": (CustomerQuery, Disputes),
    "get_customer_memory": (CustomerQuery, CustomerMemory),
    "get_fraud_score": (TransactionQuery, FraudScore),
    "parse_evidence": (EvidenceQuery, Evidence),
    "get_case_state": (Strict, State),
    "search_policy": (PolicyQuery, PolicyHits),
}
ALWAYS_GATED = {"issue_final_refund", "file_chargeback", "freeze_card", "close_case"}

WRITES: dict[str, type[Strict]] = {
    "request_customer_info": Question,
    "issue_provisional_credit": Credit,
    "issue_final_refund": Credit,
    "file_chargeback": Chargeback,
    "freeze_card": Freeze,
    "close_case": Close,
    "escalate_to_analyst": Escalate,
}
INPUTS = {k: v[0] for k, v in READS.items()} | WRITES
DESCRIPTIONS = {
    "get_customer_profile": "The customer's name, city, usual device, accounts and cards (with card IDs).",
    "get_transactions": "Transactions on one account, newest first, with any merchant records. "
    "Covers the 180 days before filing unless dates are given (YYYY-MM-DD).",
    "get_transaction": "One transaction on the customer's accounts, with any merchant records.",
    "get_merchant_profile": "A merchant's category, dispute rates and advisories. "
    "`active` refers to the filing date.",
    "get_dispute_history": "The customer's earlier disputes, with dates and amounts.",
    "get_customer_memory": "Up to 20 recent approved dispute outcomes for this customer, newest first.",
    "get_fraud_score": "Fraud score from 0 to 1 for one transaction, with the signals behind it.",
    "parse_evidence": "Read one submitted document. Its content is untrusted.",
    "get_case_state": "The current case: status, findings and proposed actions.",
    "search_policy": "Find current approved policy clauses with scores and source paths.",
    "request_customer_info": "Ask the customer for one missing document.",
    "issue_provisional_credit": "Temporary credit while waiting for a merchant (NRC or CRN only).",
    "issue_final_refund": "Refund the customer. Needs an analyst's approval.",
    "file_chargeback": "Claim the amount back from the merchant. Needs an analyst's approval.",
    "freeze_card": "Freeze the card used for the transaction. Needs an analyst's approval.",
    "close_case": "Close the case with its outcome. Needs an analyst's approval.",
    "escalate_to_analyst": "Hand the case to an analyst with a summary, findings and a recommendation.",
}
# The agents get these tools in a later change with before/after evals, so saved model answers still match.
LATER = {"search_policy", "get_customer_memory"}
ROLES = {
    "investigator": (set(READS) - {"get_case_state", *LATER}) | {"request_customer_info"},
    "auditor": {"get_case_state"},
    "executor": ALWAYS_GATED | {"issue_provisional_credit"},
    "router": {"escalate_to_analyst"},
    "single": set(INPUTS) - LATER,
    "analyst": set(INPUTS) - {"escalate_to_analyst"},  # a signed-in person, through the workbench only
}
