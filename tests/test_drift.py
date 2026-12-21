import json
import random
from pathlib import Path
from typing import Any

import pytest

from simulator.drift import compare, ks, main, psi, sizes


def session(kind: str, amount: float | None, category: str | None, confidence: float) -> dict[str, Any]:
    live = {"confidence": confidence, "error": None}
    return {"dispute_type": kind, "amount_egp": amount, "merchant_category": category, "live": live}


def traffic(seed: int, fraud: float, size: float, count: int = 300) -> list[dict[str, Any]]:
    rng = random.Random(seed)  # noqa: S311
    return [
        session(
            "FRD" if rng.random() < fraud else rng.choice(["DUP", "AMT", "SUB"]),
            rng.lognormvariate(size, 1),
            rng.choice(["groceries", "travel", "electronics"]),
            rng.choice([0.8, 0.9, 0.95]),
        )
        for _ in range(count)
    ]


def test_psi_matches_a_hand_calculation() -> None:
    # Shares 50/50 against 80/20: 0.3*ln(1.6) + 0.3*ln(2.5) = 0.4159. The half counts move it a little.
    assert psi(["a"] * 5000 + ["b"] * 5000, ["a"] * 8000 + ["b"] * 2000) == pytest.approx(0.4159, abs=1e-3)
    assert psi(["a", "b"], ["a", "b"]) == 0


def test_psi_stays_finite_when_a_group_is_new() -> None:
    assert 0.2 < psi(["a"] * 100, ["a"] * 50 + ["b"] * 50) < 10


def test_sizes_split_the_reference_into_equal_groups() -> None:
    values = [float(n) for n in range(100)]
    groups = sizes(values, values)
    assert [groups.count(g) for g in range(5)] == [20] * 5


def test_ks_matches_known_values() -> None:
    same = [float(n) for n in range(200)]
    assert ks(same, same) == (0, 1.0)
    gap, p = ks(same, [v + 40 for v in same])
    assert gap == pytest.approx(0.2)
    assert p == pytest.approx(0.00056, rel=0.15)  # scipy.stats.ks_2samp(method="asymp") gives 0.00055


def test_normal_traffic_with_another_seed_is_not_drift() -> None:
    assert not any(f["drifted"] for f in compare(traffic(1, 0.2, 6), traffic(2, 0.2, 6)))


def test_a_wave_of_large_fraud_claims_is_drift() -> None:
    found = {f["feature"]: f["drifted"] for f in compare(traffic(1, 0.2, 6), traffic(2, 0.7, 8))}
    assert found["dispute_type"] and found["amount_egp"]
    assert not found["merchant_category"]


def test_failed_runs_do_not_count_as_low_confidence() -> None:
    down = [session("DUP", 10, "travel", 0) for _ in range(50)]
    for s in down:
        s["live"]["error"] = "CacheMiss: no saved answer"
    result = compare(traffic(1, 0.2, 6), traffic(2, 0.2, 6) + down)
    assert next(f for f in result if f["feature"] == "confidence")["sizes"] == [300, 300]


def test_the_report_names_both_runs(tmp_path: Path) -> None:
    head = {"mode": "steady", "seed": 1, "git_sha": "abc", "started_at": "2026-12-22T10:00:00+00:00"}
    for name, fraud in (("a", 0.2), ("b", 0.8)):
        body = head | {"sessions": traffic(3, fraud, 6)}
        (tmp_path / f"{name}.json").write_text(json.dumps(body), encoding="utf-8")
    path = main([str(tmp_path / "a.json"), str(tmp_path / "b.json"), "--out", str(tmp_path)])
    report = json.loads(path.read_text(encoding="utf-8"))
    assert report["drifted"] and report["reference"]["file"] == "a.json"
