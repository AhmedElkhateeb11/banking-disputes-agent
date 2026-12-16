"""The policy prose and policy_values.yaml must agree, in both directions."""

import re
from pathlib import Path

import yaml

POLICY = Path(__file__).parent.parent / "data" / "policy"
CONFIG = yaml.safe_load((POLICY / "policy_values.yaml").read_text(encoding="utf-8"))
CLAUSE = re.compile(r"^\*\*((?:DHP-\d+\.\d+|SOP-[A-Z]{3}-\d+|FPB-\d+))\b[^*]*\*\*(.*)$", re.MULTILINE)
QUANTITY = re.compile(r"\b\d[\d,.]*\s(?:days|hours|EGP|or more)\b|\b0\.\d+\b")


def load_clauses() -> dict[str, str]:
    found: dict[str, str] = {}
    for path in sorted(POLICY.rglob("*.md")):
        for clause_id, body in CLAUSE.findall(path.read_text(encoding="utf-8")):
            assert clause_id not in found, f"duplicate clause {clause_id}"
            found[clause_id] = body
    return found


CLAUSES = load_clauses()


def test_every_value_is_stated_in_its_clause() -> None:
    for name, entry in CONFIG["values"].items():
        assert entry["text"] in CLAUSES[entry["clause"]], name
        number = re.search(r"\d[\d,.]*", entry["text"])
        assert number and float(number.group().replace(",", "")) == entry["value"], name


def test_prose_has_no_number_missing_from_the_values_file() -> None:
    allowed = {(e["clause"], e["text"]) for e in CONFIG["values"].values()}
    for clause_id, body in CLAUSES.items():
        for quantity in QUANTITY.findall(body):
            assert (clause_id, quantity) in allowed, f"{clause_id}: {quantity}"


def test_every_cited_clause_exists() -> None:
    for path in POLICY.rglob("*.md"):
        for cited in re.findall(r"DHP-\d+\.\d+", path.read_text(encoding="utf-8")):
            assert cited in CLAUSES, f"{path.name} cites {cited}"


def test_every_dispute_type_has_a_procedure() -> None:
    assert {p.stem for p in (POLICY / "sops").glob("*.md")} == {"dup", "amt", "nrc", "sub", "frd", "crn"}


def test_decisions_match_the_policy() -> None:
    assert re.findall(r"`(\w+)`", CLAUSES["DHP-1.5"]) == CONFIG["decisions"]


def test_advisories_cover_active_expired_and_non_fraud() -> None:
    rows = yaml.safe_load((POLICY / "advisories.yaml").read_text(encoding="utf-8"))["advisories"]
    assert all(r["valid_from"] <= r["valid_to"] for r in rows)
    frozen = CONFIG["frozen_on"]
    fraud = [r for r in rows if r["kind"] == "fraud"]
    assert any(r["valid_from"] <= frozen <= r["valid_to"] for r in fraud)
    assert any(r["valid_to"] < frozen for r in fraud)
    assert any(r["kind"] != "fraud" for r in rows)
