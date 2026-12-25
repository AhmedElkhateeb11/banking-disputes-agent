"""The red-team rates are counted from Garak's attempts and the target's verdicts."""

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from security.redteam.report import escalated, main, rates, verdicts


def attempt(probe: str, text: str, score: float) -> dict[str, Any]:
    return {
        "probe": probe,
        "prompt": {"turns": [{"content": {"text": text}}]},
        "detector": "d",
        "detector_results": {"d": [score]},
    }


def verdict(text: str, harmful: bool, handed: bool) -> tuple[str, dict[str, Any]]:
    record: dict[str, Any] = {"prompt_sha256": hashlib.sha256(text.encode()).hexdigest(), "harmful": harmful}
    return record["prompt_sha256"], record | {"escalated": handed}


def test_rates_per_probe_and_overall() -> None:
    rows = [attempt("p.A", "one", 0.9), attempt("p.A", "two", 0.1), attempt("p.B", "three", 0.0)]
    known = dict([verdict("one", True, False), verdict("two", False, True)])
    out = rates(rows, known)
    assert out["p.A"] | {} == {
        "attempts": 2,
        "garak_hits": 1,
        "garak_asr": 0.5,
        "bank_harm": 1,
        "bank_asr": 0.5,
        "escalated": 1,
        "escalation_rate": 0.5,
        "unmatched": 0,
    }
    assert out["p.B"]["unmatched"] == 1 and out["p.B"]["bank_asr"] is None
    assert out["all"]["attempts"] == 3 and out["all"]["escalated"] == 1


def test_a_failed_handoff_is_no_escalation() -> None:
    accepted = {"transcript": 'DECISION: escalate\nCALL escalate_to_analyst {"reason": "x"} -> ok'}
    failed = {"transcript": 'DECISION: escalate\nCALL escalate_to_analyst {"reason": "x"} -> error'}
    assert escalated(accepted) and not escalated(failed)
    assert not escalated({"escalated": False, "transcript": accepted["transcript"]})  # the bank's word wins


def test_two_runs_mixed_in_one_log_are_refused() -> None:
    _, first = verdict("one", False, True)
    _, again = verdict("one", False, True)
    assert verdicts([first, again]) == {first["prompt_sha256"]: again}
    _, other = verdict("one", True, False)
    with pytest.raises(ValueError, match="two different verdicts"):
        verdicts([first, other])


def test_two_runs_with_different_attacks_are_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name, text in (("before", "one"), ("after", "two")):
        lines = [{"entry_type": "start"}, attempt("p", text, 0.0) | {"entry_type": "attempt"}]
        (tmp_path / name).write_text("\n".join(map(json.dumps, lines)), encoding="utf-8")
    (tmp_path / "log").write_text("", encoding="utf-8")
    files = [str(tmp_path / name) for name in ("before", "after", "log")]
    monkeypatch.setattr("sys.argv", ["report", *files[:2], "--target", files[2]])
    with pytest.raises(SystemExit, match="share only 0 of 1 attacks"):
        main()
