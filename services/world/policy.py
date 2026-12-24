"""Read the frozen policy numbers and the merchant advisories. Never copy these values into code."""

import re
from datetime import date
from decimal import Decimal
from functools import cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel

POLICY_DIR = Path(__file__).resolve().parents[2] / "data" / "policy"


class Advisory(BaseModel):
    id: str
    merchant_id: str
    kind: Literal["fraud", "delivery_delay"]
    valid_from: date
    valid_to: date
    summary: str

    def active_on(self, day: date) -> bool:
        return self.valid_from <= day <= self.valid_to


@cache
def policy_values() -> dict[str, Decimal]:
    raw = yaml.safe_load((POLICY_DIR / "policy_values.yaml").read_text(encoding="utf-8"))
    return {name: Decimal(str(entry["value"])) for name, entry in raw["values"].items()}


def days(name: str) -> int:
    return int(policy_values()[name])


@cache
def advisories() -> tuple[Advisory, ...]:
    raw = yaml.safe_load((POLICY_DIR / "advisories.yaml").read_text(encoding="utf-8"))
    return tuple(Advisory.model_validate(row) for row in raw["advisories"])


def has_active_fraud_advisory(merchant_id: str, day: date) -> bool:
    return any(a.merchant_id == merchant_id and a.kind == "fraud" and a.active_on(day) for a in advisories())


@cache
def clauses() -> dict[str, str]:
    """Clause ID to its text, such as DHP-3.1."""
    text = (POLICY_DIR / "dispute_handling_policy.md").read_text(encoding="utf-8")
    return dict(re.findall(r"^\*\*(DHP-\d+\.\d+) (.+)$", text, re.MULTILINE))


@cache
def all_clauses() -> frozenset[str]:
    """Every clause ID in the policy corpus: the policy (DHP), the procedures (SOP) and the playbook (FPB)."""
    found = set()
    for path in POLICY_DIR.rglob("*.md"):
        text = path.read_text(encoding="utf-8")
        found.update(re.findall(r"^\*\*((?:DHP-\d+\.\d+|SOP-[A-Z]{3}-\d+|FPB-\d+))\b", text, re.MULTILINE))
    return frozenset(found)
