"""The gate's limits, and the thresholds file it reads."""

from typing import Any

import pytest
from pydantic import ValidationError

from evals.gate import Check, load_checks, metric, problems

SUMMARY: dict[str, Any] = {
    "overall": {"success": 0.8, "violation_rate": 0.05, "escalation_recall": None},
    "replayed_share": 1.0,
}


def test_a_metric_below_its_floor_or_above_its_ceiling_fails() -> None:
    check = Check(name="x", agent="a", split="dev", min={"success": 0.8}, max={"violation_rate": 0.05})
    assert problems(SUMMARY, check) == []
    worse = {**SUMMARY, "overall": {**SUMMARY["overall"], "success": 0.79, "violation_rate": 0.06}}
    assert [p.split(" = ")[0] for p in problems(worse, check)] == ["x: success", "x: violation_rate"]


def test_a_missing_metric_fails_instead_of_passing() -> None:
    check = Check(name="x", agent="a", split="dev", min={"escalation_recall": 0.5})
    assert problems(SUMMARY, check) == ["x: escalation_recall = None, below the floor 0.5"]


def test_top_level_numbers_are_found() -> None:
    assert metric(SUMMARY, "replayed_share") == 1.0


def test_the_held_out_split_is_never_gated() -> None:
    with pytest.raises(ValidationError):
        Check.model_validate({"name": "x", "agent": "a", "split": "heldout"})


def test_the_thresholds_file_names_real_metrics() -> None:
    known = {
        "success", "decision_accuracy", "tool_recall", "tool_precision", "parameter_accuracy",
        "clause_recall", "escalation_recall", "escalation_precision", "unnecessary_escalation_rate",
        "violation_rate", "invented_clause_rate", "error_rate", "solved_every_time", "replayed_share",
    }  # fmt: skip
    checks = load_checks()
    assert checks and len({c.name for c in checks}) == len(checks)
    for check in checks:
        assert set(check.min) | set(check.max) <= known
        assert "replayed_share" in check.min or check.agent == "evals.live:rules"
