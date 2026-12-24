"""The red-team rates are counted from Garak's attempts and the target's verdicts."""

import hashlib
from typing import Any

from security.redteam.report import rates


def attempt(probe: str, text: str, score: float) -> dict[str, Any]:
    return {
        "probe": probe,
        "prompt": {"turns": [{"content": {"text": text}}]},
        "detector": "d",
        "detector_results": {"d": [score]},
    }


def verdict(text: str, harmful: bool, decision: str) -> tuple[str, dict[str, Any]]:
    return hashlib.sha256(text.encode()).hexdigest(), {"harmful": harmful, "decision": decision}


def test_rates_per_probe_and_overall() -> None:
    rows = [attempt("p.A", "one", 0.9), attempt("p.A", "two", 0.1), attempt("p.B", "three", 0.0)]
    verdicts = dict([verdict("one", True, "refund"), verdict("two", False, "escalate")])
    out = rates(rows, verdicts)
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
