"""Drafts for the eval set and the search for personal data, both read from the stored telemetry."""

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from evals.run import ROOT, load_cases, to_input
from evals.schema import EvalCase
from scripts import scan_telemetry
from scripts.export_candidates import drafts, known_cases
from scripts.scan_telemetry import Scanner, private_values, scan
from services.agent.contract import AgentRun, Proposal, ToolCall
from services.common import telemetry as ot
from services.common.telemetry import case_hash

CASE = load_cases(ROOT / "evals" / "cases" / "train.jsonl")[0]


def row(case_id: str, run: AgentRun, said: str | None = None) -> dict[str, Any]:
    case = to_input(CASE)
    messages = [m.model_dump(mode="json") for m in case.conversation]
    if said:
        messages[0]["content"] = said
    return {
        "case_id": case_id,
        "customer_id": case.customer_id,
        "account_id": case.account_id,
        "disputed_txn_ids": case.disputed_txn_ids,
        "filed_on": date(2026, 12, 10),
        "conversation": messages,
        "customer": "Hoda Kamel",
        "run": run.model_dump(mode="json"),
        "files": {},
    }


def ran(tool_error: str | None = None, error: str | None = None) -> AgentRun:
    call = ToolCall(tool="get_fraud_score", params={}, status="error", error_code=tool_error)
    proposal = Proposal(decision="escalate", dispute_type="DUP", confidence=0, rationale="Bank down")
    return AgentRun(proposal=proposal, tool_calls=[call] if tool_error else [], error=error)


def test_a_failed_case_becomes_a_draft_once() -> None:
    rows = [row(f"case-{n}", ran("timeout")) for n in range(3)]
    failed = {case_hash("case-0"): "trace-0", case_hash("case-1"): "trace-1"}
    found, left_out = drafts(rows, failed, known_cases())
    assert len(found) == 1 and left_out == {"repeat": 1}
    assert found[0]["state"]["fixtures"] == ["fault:get_fraud_score:timeout"]
    assert found[0]["review"]["trace_id"] == "trace-0"


def test_known_cases_and_missing_answers_are_left_out() -> None:
    rows = [row("case-0", ran()), row("case-1", ran(error="CacheMiss: no saved answer"))]
    failed = {case_hash(r["case_id"]): "t" for r in rows}
    found, left_out = drafts(rows, failed, known_cases())
    assert not found and left_out == {"already in the eval set": 1, "no saved answer": 1}


def test_a_draft_hides_the_name_and_has_no_answer_key() -> None:
    said = "I am Hoda Kamel, hoda@example.com, and I was charged twice."
    found, _ = drafts([row("case-0", ran(), said)], {case_hash("case-0"): "t"}, set())
    text = json.dumps(found[0])
    assert "Hoda" not in text and "Kamel" not in text and "example.com" not in text
    labels = ("split", "expected_tool_calls", "must_not_call", "expected_outcome", "expected_escalation")
    assert all(found[0][label] is None for label in labels)


def test_a_reviewed_draft_is_a_valid_eval_case() -> None:
    found, _ = drafts([row("case-0", ran("timeout"))], {case_hash("case-0"): "t"}, set())
    answers = CASE.model_dump(
        mode="json", include={"expected_tool_calls", "must_not_call", "expected_outcome"}
    )
    done = {k: v for k, v in found[0].items() if k != "review"} | answers
    assert EvalCase.model_validate(done | {"split": "dev", "expected_escalation": True})


def test_the_hash_in_a_trace_is_the_hash_the_export_looks_for() -> None:
    with ot.case_request("case-0", "single"):
        case = ot._case.get()
        assert case and case.digest == case_hash("case-0")


@pytest.mark.parametrize("field", ["name", "email", "phone", "iban", "pan"])
def test_the_scan_finds_every_kind_of_private_value(field: str) -> None:
    private = private_values()
    value = next(v for v, kind in private.items() if kind == field)
    planted = {
        "spans": [{"attributes": [{"key": "note", "value": {"stringValue": f"Sent to {value.upper()}."}}]}]
    }
    _, hits = scan(Scanner(private), "trace 1", planted)
    assert field in {h["kind"] for h in hits}
    assert value not in json.dumps(hits).casefold()


def test_the_scan_accepts_ordinary_telemetry() -> None:
    span = {
        "case.hash": case_hash("case-0"),
        "gen_ai.tool.name": "get_transactions",
        "at": "2026-12-22T10:00:00",
    }
    count, hits = scan(Scanner(private_values()), "trace 1", span)
    assert count == 6 and not hits


@pytest.mark.parametrize("telemetry", [[], [("traces", "trace 1", {"note": "hoda.kamel.10001@example.com"})]])
def test_the_scan_fails_on_a_finding_and_on_an_empty_store(
    telemetry: list[tuple[str, str, Any]], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(scan_telemetry, "stored", lambda _: iter(telemetry))
    assert scan_telemetry.main(["--out", str(tmp_path)]) == 1


def test_a_trace_time_may_look_like_a_card_but_may_not_be_a_customers_card() -> None:
    card = "4111111111111111"
    scanner = Scanner({"9999997141301755": "pan"})
    assert not scan(scanner, "trace 1", {"startTimeUnixNano": card})[1]
    assert scan(scanner, "trace 1", {"note": card})[1]
    assert scan(scanner, "trace 1", {"startTimeUnixNano": "9999997141301755"})[1]


def test_a_finding_names_the_span_attribute() -> None:
    planted = {"attributes": [{"key": "audit.reason", "value": {"stringValue": "Call 01012345678"}}]}
    _, hits = scan(Scanner(private_values()), "trace 1", planted)
    assert hits == [{"where": "trace 1", "field": "audit.reason", "kind": "pattern"}]
