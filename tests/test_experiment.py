from typing import Any

import pytest

from simulator.experiment import analyse, mcnemar, pairs


def arm(success: bool, version: str = "v1", error: str | None = None, bad: bool = False) -> dict[str, Any]:
    return {
        "version": version,
        "success": success,
        "escalated": False,
        "violations": ["forbidden: freeze_card"] if bad else [],
        "error": error,
        "model_seconds": 10.0,
        "input_tokens": 100,
        "cost": 0.1,
    }


def session(
    case: str, live: dict[str, Any], shadow: dict[str, Any] | None, fault: str = "none"
) -> dict[str, Any]:
    return {"case": case, "fault": fault, "live": live, "shadow": shadow}


def test_only_clean_pairs_count_and_a_repeated_case_counts_once() -> None:
    good = arm(True)
    sessions = [
        session("A", good, arm(False)),
        session("A", good, good),
        session("B", good, good, fault="get_fraud_score:timeout:lasting"),
        session("C", good, None),
        session("D", good, arm(False, error="CacheMiss: no saved answer")),
    ]
    assert list(pairs(sessions)) == ["A", "D"]
    assert pairs(sessions)["A"][1]["success"] is False
    result = analyse(sessions)
    assert result["cases_compared"] == 1
    assert result["no_saved_answer"] == {"live": [], "shadow": ["D"]}
    assert result["solved_if_missing_counts_as_unsolved"]["cases"] == 2


def test_mcnemar_is_the_exact_coin_toss_probability() -> None:
    assert mcnemar(0, 5) == pytest.approx(2 / 32)
    assert mcnemar(3, 3) == 1
    assert mcnemar(0, 0) == 1


def test_a_clearly_better_and_safe_shadow_is_promoted() -> None:
    sessions = [session(str(n), arm(n % 2 == 0), arm(True, "v2")) for n in range(60)]
    result = analyse(sessions)
    assert result["promote"] and result["solved_only_by"] == {"live": 0, "shadow": 30}


def test_a_better_shadow_that_breaks_rules_is_not_promoted() -> None:
    sessions = [session(str(n), arm(n % 2 == 0), arm(True, "v2", bad=n == 0)) for n in range(60)]
    result = analyse(sessions)
    assert result["rule"] == {"solves_enough": True, "no_more_forbidden_actions": False}
    assert not result["promote"]


def test_a_worse_shadow_is_not_promoted() -> None:
    assert not analyse([session(str(n), arm(True), arm(n % 4 != 0, "v2")) for n in range(60)])["promote"]
