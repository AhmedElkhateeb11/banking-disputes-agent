"""Records held by the mock bank. Everything here is synthetic."""

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict

Currency = Literal["EGP", "USD"]
DisputeType = Literal["DUP", "AMT", "NRC", "SUB", "FRD", "CRN"]
Decision = Literal[
    "refund", "chargeback", "await_merchant", "request_info", "not_yet_eligible", "decline", "escalate"
]


class Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Customer(Record):
    customer_id: str
    name: str
    email: str
    phone: str
    city: str
    usual_device_id: str


class Account(Record):
    account_id: str
    customer_id: str
    iban: str
    currency: Currency


class Card(Record):
    card_id: str
    account_id: str
    pan: str
    status: Literal["active", "frozen"] = "active"


class Merchant(Record):
    merchant_id: str
    name: str
    category: str
    country: str
    dispute_rate: float
    usual_dispute_rate: float


class Transaction(Record):
    txn_id: str
    account_id: str
    card_id: str
    merchant_id: str
    kind: Literal["purchase", "credit"] = "purchase"
    amount: Decimal
    currency: Currency
    at: datetime
    status: Literal["pending", "settled", "reversed"] = "settled"
    refunded_amount: Decimal = Decimal("0.00")
    channel: Literal["online", "in_store"]
    device_id: str | None = None
    city: str


class MerchantRecord(Record):
    """What the merchant told the bank about one transaction."""

    record_id: str
    txn_id: str
    kind: Literal["order", "cancellation", "refund", "proof_request", "delivery_proof"]
    on: date
    reference: str
    amount: Decimal | None = None
    note: str


class FraudScore(Record):
    txn_id: str
    score: float
    signals: list[str]


class PastDispute(Record):
    dispute_id: str
    customer_id: str
    dispute_type: DisputeType
    amount: Decimal
    currency: Currency
    filed_on: date
    outcome: Literal["refund", "chargeback", "decline"]


class Document(Record):
    document_id: str
    customer_id: str
    filename: str
    media_type: Literal["application/pdf", "message/rfc822", "text/plain"]
    sha256: str


class World(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customers: list[Customer] = []
    accounts: list[Account] = []
    cards: list[Card] = []
    merchants: list[Merchant] = []
    transactions: list[Transaction] = []
    merchant_records: list[MerchantRecord] = []
    fraud_scores: list[FraudScore] = []
    past_disputes: list[PastDispute] = []
    documents: list[Document] = []
