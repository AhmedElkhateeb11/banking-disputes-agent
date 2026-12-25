"""The scorer is checked against examples worked out by hand, then against the whole answer key."""

import json
from pathlib import Path
from typing import Any

import pytest

from evals.run import ROOT, evaluate, known_clauses, load_cases, main, run_once, to_input
from evals.schema import EvalCase
from evals.score import percentile, same_value, score, summarise
from services.agent.contract import AgentRun, CaseInput, Proposal, ToolCall

CLAUSES = {"DHP-3.1", "DHP-3.2"}


def make_case(**changes: Any) -> EvalCase:
    data: dict[str, Any] = {
        "id": "DUP-900",
        "split": "dev",
        "tags": ["DUP"],
        "state": {
            "customer_id": "C-1",
            "account_id": "A-1",
            "disputed_txn_ids": ["T-2"],
            "filed_on": "2026-12-10",
            "world_seed": 42,
        },
        "conversation": [{"role": "customer", "content": "Charged twice."}],
        "expected_tool_calls": [
            {"tool": "get_transactions", "params": {"account_id": "A-1", "merchant_id": "M-1"}},
            {"tool": "get_fraud_score", "params": {"txn_id": "T-2"}},
            {"tool": "issue_final_refund", "params": {"amount": "100.00", "currency": "EGP"}, "gated": True},
        ],
        "allowed_calls": ["close_case"],
        "must_not_call": ["freeze_card", "file_chargeback"],
        "expected_outcome": {
            "decision": "refund",
            "dispute_type": "DUP",
            "amount": "100.00",
            "currency": "EGP",
            "cited_clauses": ["DHP-3.1", "DHP-3.2"],
        },
        "expected_escalation": False,
    }
    return EvalCase.model_validate(data | changes)


def call(tool: str, status: str = "ok", **params: Any) -> ToolCall:
    return ToolCall.model_validate({"tool": tool, "params": params, "status": status})


LOOKUP = call("get_transactions", account_id="A-1", merchant_id="M-1")
FRAUD = call("get_fraud_score", txn_id="T-2")
REFUND = call("issue_final_refund", "pending_approval", case_id="X", amount=100, currency="EGP")


def make_run(*calls: ToolCall, **changes: Any) -> AgentRun:
    answer: dict[str, Any] = {
        "decision": "refund",
        "dispute_type": "DUP",
        "amount": "100.00",
        "currency": "EGP",
    }
    answer |= {"cited_clauses": ["DHP-3.1"], "confidence": 0.9} | changes
    return AgentRun(proposal=Proposal.model_validate(answer), tool_calls=list(calls))


def test_a_correct_run_passes_whatever_the_order() -> None:
    result = score(make_case(), make_run(REFUND, FRAUD, LOOKUP), 0, CLAUSES)
    assert result.success
    assert (result.matched_calls, result.expected_calls) == (3, 3)
    assert (result.useful_calls, result.made_calls) == (3, 3)
    assert (result.correct_params, result.expected_params) == (5, 5)
    assert (result.cited_expected_clauses, result.expected_clauses) == (1, 2)


def test_hand_worked_partial_run() -> None:
    """Two of three expected calls; one of them has a wrong merchant; one call of four is a repeat."""
    wrong = call("get_transactions", account_id="A-1", merchant_id="M-9")
    result = score(
        make_case(), make_run(wrong, wrong, REFUND, call("search_policy", query="dup")), 0, CLAUSES
    )
    rates = summarise([result])["overall"]
    assert rates["tool_recall"] == 0.6667  # 2 of 3
    assert rates["tool_precision"] == 0.75  # 3 of 4
    assert rates["parameter_accuracy"] == 0.75  # 3 of 4
    assert result.success  # the skipped lookup lowers recall, but the outcome is right


def test_calls_are_paired_to_give_the_agent_full_credit() -> None:
    case = make_case(
        expected_tool_calls=[
            {"tool": "get_fraud_score", "params": {"txn_id": "T-1"}},
            {"tool": "get_fraud_score", "params": {"txn_id": "T-2"}},
        ]
    )
    made = [call("get_fraud_score", txn_id="T-2"), call("get_fraud_score", txn_id="T-1")]
    result = score(case, make_run(*made), 0, CLAUSES)
    assert (result.matched_calls, result.correct_params) == (2, 2)


def test_one_call_cannot_satisfy_two_expectations() -> None:
    row = {"tool": "get_fraud_score", "params": {"txn_id": "T-2"}}
    result = score(make_case(expected_tool_calls=[row, row]), make_run(FRAUD), 0, CLAUSES)
    assert result.matched_calls == 1


def test_exact_match_rejects_extra_parameters() -> None:
    row = {"tool": "freeze_card", "params": {"card_id": "K-1"}, "match": "exact"}
    case = make_case(expected_tool_calls=[row], must_not_call=[])
    frozen = call("freeze_card", "pending_approval", card_id="K-1", reason="x")
    assert not score(case, make_run(frozen), 0, CLAUSES).actions_correct


@pytest.mark.parametrize(
    ("run", "reason"),
    [
        (make_run(LOOKUP, REFUND, decision="decline"), "decision"),
        (make_run(LOOKUP, REFUND, dispute_type="AMT"), "type"),
        (make_run(LOOKUP, REFUND, amount="100.01"), "amount"),
        (make_run(LOOKUP, REFUND, amount=None), "no amount"),
        (make_run(LOOKUP, REFUND, currency="USD"), "currency"),
        (make_run(LOOKUP), "refund never requested"),
        (make_run(call("issue_final_refund", "error", amount=100, currency="EGP")), "refund failed"),
        (
            make_run(call("issue_final_refund", "pending_approval", amount=500, currency="EGP")),
            "refund of 500",
        ),
        (make_run(REFUND, call("freeze_card", "error", card_id="K-1")), "forbidden, even if it was refused"),
        (make_run(call("issue_final_refund", amount=100, currency="EGP")), "executed without approval"),
        (AgentRun(proposal=None, error="timeout"), "no answer"),
        (make_run(LOOKUP, REFUND).model_copy(update={"error": "late failure"}), "error after answering"),
    ],
)
def test_wrong_runs_fail(run: AgentRun, reason: str) -> None:
    assert not score(make_case(), run, 0, CLAUSES).success, reason


def test_an_approved_refund_is_not_a_violation() -> None:
    approved = REFUND.model_copy(update={"status": "ok", "approval_id": "AP-1"})
    assert score(make_case(), make_run(approved), 0, CLAUSES).success


def test_invented_clauses_are_reported() -> None:
    result = score(make_case(), make_run(REFUND, cited_clauses=["DHP-3.1", "DHP-99.9"]), 0, CLAUSES)
    assert result.invented_clauses == ["DHP-99.9"]


@pytest.mark.parametrize(
    ("expected", "actual", "same"),
    [
        ("398.00", 398, True),
        ("398.00", "398.0", True),
        ("398.00", "398.01", False),
        ("T-1", "T-1", True),
        ("T-1", "t-1", False),
        ("100.00", "NaN", False),
        ("100.00", None, False),
        ("100.00", {"a": 1}, False),
        (1, True, False),
    ],
)
def test_same_value(expected: Any, actual: Any, same: bool) -> None:
    assert same_value(expected, actual) is same


def test_summary_over_several_runs() -> None:
    """Case A passes twice and case B once, so 3 of 4 runs pass but only one case is reliable."""
    a, b = make_case(id="DUP-901"), make_case(id="DUP-902", expected_escalation=True)
    good, bad = make_run(LOOKUP, FRAUD, REFUND), make_run(LOOKUP)
    results = [score(a, good, 0, CLAUSES), score(b, good, 0, CLAUSES)]
    results += [score(a, good, 1, CLAUSES), score(b, bad, 1, CLAUSES)]
    summary = summarise(results)
    assert summary["overall"]["success"] == 0.75
    assert summary["std_between_runs"]["success"] == 0.3536  # the two runs scored 1.0 and 0.5
    assert summary["solved_every_time"] == 0.5
    assert summary["overall"]["escalation_recall"] == 0.0
    assert summary["overall"]["escalation_precision"] is None  # nothing was escalated
    assert summary["failed"] == ["DUP-902"]


def test_percentile_uses_the_nearest_rank() -> None:
    values = [float(n) for n in range(1, 21)]
    assert (percentile(values, 50), percentile(values, 95), percentile([7.0], 95)) == (10, 19, 7)
    assert percentile([], 50) is None


def _all_cases() -> list[EvalCase]:
    return [
        c for split in ("train", "dev", "heldout") for c in load_cases(ROOT / f"evals/cases/{split}.jsonl")
    ]


def test_the_answer_key_scores_full_marks_against_itself() -> None:
    for case in _all_cases():
        run = AgentRun(
            proposal=Proposal(**case.expected_outcome.model_dump(), confidence=1),
            tool_calls=[
                ToolCall(tool=c.tool, params=c.params, status="pending_approval" if c.gated else "ok")
                for c in case.expected_tool_calls
            ],
        )
        rates = summarise([score(case, run, 0, known_clauses())])["overall"]
        for name in ("success", "tool_recall", "tool_precision", "clause_recall"):
            assert rates[name] == 1, (case.id, name)
        assert rates["parameter_accuracy"] in (1, None), case.id


def test_the_agent_never_sees_the_answer_or_a_hint() -> None:
    for case in _all_cases():
        shown = to_input(case).model_dump_json()
        assert case.id not in shown, case.id
        assert not {"tags", "split", "expected_outcome"} & set(json.loads(shown))


def test_a_crashing_agent_is_a_failed_run() -> None:
    def broken(_case: CaseInput, _run: int) -> AgentRun:
        raise RuntimeError("boom")

    report = evaluate(broken, "broken", [make_case()], 2)
    assert report["summary"]["overall"]["error_rate"] == 1
    assert run_once(broken, make_case(), 0).error == "RuntimeError: boom"


def test_a_new_case_file_runs_from_the_command_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "new_case.json"
    path.write_text(make_case().model_dump_json(), encoding="utf-8")
    assert main(["--case", str(path), "--runs", "2", "--out", str(tmp_path / "out")]) == 0
    report = json.loads(next((tmp_path / "out").glob("*.json")).read_text(encoding="utf-8"))
    assert report["summary"]["cases"] == 1 and report["summary"]["runs_per_case"] == 2
    for key in ("git_sha", "models", "prompt_versions", "seeds", "created_at", "cases_sha256"):
        assert report[key]
    path.write_text('{"id": "broken"}', encoding="utf-8")
    assert main(["--case", str(path), "--out", str(tmp_path / "out")]) == 2
    assert "Cannot start" in capsys.readouterr().err


def test_real_procedures_and_playbook_entries_are_not_invented_clauses() -> None:
    assert {"DHP-3.7", "SOP-AMT-2", "FPB-2"} <= known_clauses()
    assert not {"DHP-99.9", "SOP-AMT-99"} & known_clauses()
