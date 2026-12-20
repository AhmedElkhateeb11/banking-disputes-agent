"""Validated case state. Only its JSON representation crosses a graph edge."""

import json
import re
from decimal import Decimal
from functools import cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import Field, PositiveInt, field_validator

from services.agent.checks import PAYS, KeyDate, WorkOut, missing_lookups, work_out
from services.agent.contract import Contract, Proposal
from services.agent.escalation import Trigger
from services.agent.shared import DOWN, BankFacts, Stop
from services.tools.schema import Amount, Identifier, Text
from services.world.models import Currency, DisputeType
from services.world.policy import POLICY_DIR

type Data = dict[str, Any]
type Template = Literal["receipt", "cancellation", "order_confirmation", "refund_promise"]
VERSIONS = {"investigator": "v3", "auditor": "v3", "executor": "v1"}
SECTION = {"DUP": 3, "AMT": 3, "SUB": 4, "NRC": 5, "CRN": 6, "FRD": 7}


class Tokens(Contract):
    investigator: PositiveInt
    auditor: PositiveInt
    executor: PositiveInt


class Budgets(Contract):
    tool_calls: PositiveInt
    graph_steps: PositiveInt
    seconds: PositiveInt
    auditor_rounds: PositiveInt
    returns: PositiveInt
    executor_refusals: PositiveInt
    input_tokens: Tokens


@cache
def budgets() -> Budgets:
    return Budgets.model_validate(
        yaml.safe_load(Path("config/budgets.yaml").read_text(encoding="utf8")), strict=True
    )


@cache
def prompt(role: str) -> str:
    return Path(f"prompts/{role}/{VERSIONS[role]}.md").read_text(encoding="utf8").strip()


@cache
def policy(kind: DisputeType) -> str:
    text = (POLICY_DIR / "dispute_handling_policy.md").read_text(encoding="utf8")
    sections = re.split(r"(?m)^## (?=\d+\.)", text)[1:]
    parts = ["## " + s for s in sections if int(s.split(".")[0]) in {1, 2, 8, 10, 11, SECTION[kind]}]
    parts.append((POLICY_DIR / "sops" / f"{kind.lower()}.md").read_text(encoding="utf8"))
    if kind == "FRD":
        parts.append((POLICY_DIR / "fraud_playbook.md").read_text(encoding="utf8"))
    return "\n".join(parts)


class Evidence(Contract):
    source: Identifier
    fact: str = Field(min_length=1, max_length=200)


class Findings(Contract):
    dispute_type: DisputeType
    summary: str
    add: list[Amount] = Field(min_length=1, max_length=20)
    subtract: list[Amount] = Field(max_length=20)
    currency: Currency
    dates: list[KeyDate] = Field(max_length=3)
    missing_document: Template | Literal["none"]
    document_problem: Literal["none", "altered", "contradicts_itself", "gives_orders_to_the_bank"]
    problem_detail: str = Field(max_length=300)
    evidence: list[Evidence] = Field(max_length=10)

    @field_validator("summary")
    @classmethod
    def short(cls, value: str) -> str:
        if not 1 <= len(value.split()) <= 120:
            raise ValueError("Give a summary of 1 to 120 words")
        return value

    def calculation(self, kind: DisputeType) -> WorkOut:
        return WorkOut(
            dispute_type=kind,
            facts=self.summary,
            add=self.add,
            subtract=self.subtract,
            dates=self.dates,
            currency=self.currency,
        )


class Verdict(Proposal):
    question: Text | None = None
    ask_customer_for: Template | None = None


@cache
def clauses(kind: DisputeType) -> list[str]:
    return re.findall(r"(?m)^\*\*(DHP-\d+\.\d+) ", policy(kind))


@cache
def verdict_schema(kind: DisputeType) -> Data:
    """The model writes the fields in this order and skips every optional one. So the reasons come before
    the decision, all fields are required, and it can only cite clauses that it was shown."""
    order = ["rationale", "dispute_type", "decision", "amount", "currency", "cited_clauses"]
    order += ["ask_customer_for", "question", "confidence"]
    schema = Verdict.model_json_schema()
    fields = {name: schema["properties"][name] for name in order}
    for field in fields.values():
        field.pop("default", None)
    fields["rationale"]["maxLength"] = 900  # the bank takes at most 1024 characters
    fields["cited_clauses"] |= {"items": {"enum": clauses(kind)}, "minItems": 1, "maxItems": 6}
    return schema | {"properties": fields, "required": order}


class State(BankFacts):
    messages: list[Data] = Field(default_factory=list)
    plan: list[str] = Field(default_factory=list)
    findings: Findings | None = None
    verdict: Verdict | None = None
    proposal: Proposal | None = None
    why: Trigger | None = None
    route: str = "investigator"
    steps: int = 0
    rounds: int = 0
    returns: int = 0
    corrections: list[str] = Field(default_factory=list)
    previous: str = ""
    counts: dict[str, int] = Field(default_factory=dict)
    roles: list[str] = Field(default_factory=list)
    error: str | None = None
    elapsed: float = 0
    replayed: bool = True
    replies: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost: float = 0

    def check_findings(self, f: Findings) -> str | None:
        self.likely_type = f.dispute_type
        if missing := missing_lookups(self.case, self.calls):
            return "Look these up first: " + ", ".join(missing)
        absent = {
            c.params.get("txn_id")
            for c in self.calls
            if c.tool == "get_transaction" and c.error_code == "not_found"
        }
        for txn in self.case.disputed_txn_ids:
            if txn not in self.disputed and txn not in absent:
                return f"Check ownership and amount with get_transaction({txn})"
        sources = set(self.history)
        for call in self.calls:
            if call.status == "ok":
                sources.update(v for k, v in call.params.items() if k.endswith("_id") and isinstance(v, str))
        for item in f.evidence:
            if item.source not in sources:
                return f"Unknown source: {item.source}"
        calculation = f.calculation(f.dispute_type)
        self.stated = calculation.stated()
        checks = self.dates(self.likely_type)
        if any(c.needs_merchant for c in checks):
            if any(c.tool == "get_merchant_profile" and c.error_code in DOWN for c in self.calls):
                raise Stop("The merchant profile needed for the deadline is unavailable")
            return "Look up get_merchant_profile for the disputed merchant"
        self.sums = work_out(calculation, checks)
        self.currency = f.currency
        self.facts = f.summary
        self.findings = f
        return None

    def audit_input(self) -> str:
        purchases = list(self.disputed.values())
        merchants = {p.merchant_id for p in purchases}
        others = [
            t for t in self.history.values() if t.merchant_id in merchants and t.txn_id not in self.disputed
        ]
        return json.dumps(
            {
                "case": self.case.model_dump(mode="json", exclude={"case_id", "conversation"}),
                "review_as": self.likely_type,
                "findings": self.findings.model_dump(mode="json") if self.findings else None,
                "purchases": [p.model_dump(mode="json") for p in purchases],
                "others_with_this_merchant": [t.model_dump(mode="json") for t in others[-12:]],
                "scores": self.scores,
                "calculation": self.sums,
                "feedback": self.corrections,
            },
            ensure_ascii=False,
        )

    def problem(self, v: Verdict) -> str | None:
        if v.dispute_type != self.likely_type:
            self.likely_type = v.dispute_type
            if self.findings:
                self.sums = work_out(self.findings.calculation(v.dispute_type), self.dates(v.dispute_type))
            return f"Type changed. Review again as {v.dispute_type}."
        if issue := self.ruled_out(v.decision, v.dispute_type):
            return issue
        if not v.cited_clauses or set(v.cited_clauses) - set(clauses(v.dispute_type)):
            return "Cite only DHP clauses in the supplied sections."
        in_time = not any("refund" in c.rules_out for c in self.dates(v.dispute_type))
        if v.decision == "decline" and "DHP-2.9" in v.cited_clauses and self.disputed and in_time:
            return "This case was not filed too late. Read `deadlines` again."
        if v.decision == "request_info" and not v.ask_customer_for:
            return "Choose a question template in ask_customer_for."
        if v.decision in PAYS:
            if v.amount is None or v.amount <= 0 or not v.currency:
                return "Give a positive payment amount and currency."
            remaining = sum(
                (
                    p.amount - p.refunded_amount
                    for p in self.disputed.values()
                    if p.kind == "purchase" and p.status == "settled" and p.currency == v.currency
                ),
                Decimal(0),
            )
            if v.amount > remaining:
                return "Payment exceeds the remaining purchases in that currency."
            worked_out = Decimal(self.sums["disputed_amount"]) if self.sums else v.amount
            notice = (
                f"The calculation gives {worked_out}, you gave {v.amount}. Copy the calculation, or give the "
                "same amount again and say in the rationale why the calculation is wrong."
            )
            if v.amount != worked_out and notice not in self.corrections:
                return notice
        return None
