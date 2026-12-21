"""Drift test: does new traffic still look like normal traffic?

docker compose --profile sim run --rm ops simulator.drift \
    results/simulator/<normal>.json results/simulator/<new>.json --publish

PSI (population stability index) compares shares: claim types, merchant categories, and claim sizes in five
equal groups. 0 means the same; from 0.2 the shift is taken as real, the usual rule of thumb. The KS test
(Kolmogorov-Smirnov) compares the agent's confidence scores; a p-value under 0.01 counts as drift.

--publish sends the scores to Prometheus, where the DriftDetected alert watches them.
"""

import argparse
import json
import math
import os
from bisect import bisect_right
from collections import Counter
from collections.abc import Hashable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from services.common.telemetry import drift_score, setup_telemetry

ROOT = Path(__file__).resolve().parent.parent
PSI_LIMIT = 0.2
KS_P_LIMIT = 0.01
GROUPS = 5

type Report = dict[str, Any]


def psi(reference: Sequence[Hashable], current: Sequence[Hashable]) -> float:
    """Half a count is added to each group, so a group that is empty on one side does not give infinity."""
    before, after = Counter(reference), Counter(current)
    groups = before.keys() | after.keys()
    total = 0.0
    for group in groups:
        old = (before[group] + 0.5) / (len(reference) + 0.5 * len(groups))
        new = (after[group] + 0.5) / (len(current) + 0.5 * len(groups))
        total += (new - old) * math.log(new / old)
    return total


def sizes(reference: Sequence[float], values: Sequence[float]) -> list[int]:
    """Put each value in one of five groups that hold equal shares of the reference."""
    ordered = sorted(reference)
    edges = [ordered[len(ordered) * i // GROUPS] for i in range(1, GROUPS)]
    return [bisect_right(edges, value) for value in values]


def ks(reference: Sequence[float], current: Sequence[float]) -> tuple[float, float]:
    """The largest gap between the two distributions, and its p-value (Stephens' large-sample formula)."""
    before, after = sorted(reference), sorted(current)
    gap = max(
        abs(bisect_right(before, x) / len(before) - bisect_right(after, x) / len(after))
        for x in {*before, *after}
    )
    size = math.sqrt(len(before) * len(after) / (len(before) + len(after)))
    scaled = (size + 0.12 + 0.11 / size) * gap
    if scaled < 0.2:  # the series below does not converge here, and the true value is 1
        return gap, 1.0
    p = 2 * sum((-1) ** (k - 1) * math.exp(-2 * k * k * scaled * scaled) for k in range(1, 101))
    return gap, min(1.0, max(0.0, p))


def shares(values: Sequence[Hashable]) -> dict[str, float]:
    counts = Counter(str(v) for v in values)
    return {name: round(count / len(values), 4) for name, count in sorted(counts.items())}


def compare(reference: Sequence[Report], current: Sequence[Report]) -> list[Report]:
    def values(sessions: Sequence[Report], field: str) -> list[Any]:
        found = [s[field] for s in sessions if s.get(field) is not None]
        if not found:
            raise ValueError(f"No session has a value for {field}")
        return found

    def confidences(sessions: Sequence[Report]) -> list[float]:
        # A run that broke down has confidence 0 by definition, which says nothing about the model.
        live = [s["live"] for s in sessions if s.get("live")]
        found = [a["confidence"] for a in live if not a["error"] and a["confidence"] is not None]
        if not found:
            raise ValueError("No session has a confidence")
        return found

    results = []
    for field in ("dispute_type", "merchant_category", "amount_egp"):
        before, after = values(reference, field), values(current, field)
        detail = {}
        if field == "amount_egp":
            detail = {"reference_median": sorted(before)[len(before) // 2]}
            detail |= {"current_median": sorted(after)[len(after) // 2]}
            before, after = sizes(before, before), sizes(before, after)
        value = psi(before, after)
        results.append(
            {
                "feature": field,
                "test": "psi",
                "score": round(value, 4),
                "limit": PSI_LIMIT,
                "drifted": value >= PSI_LIMIT,
                "reference": shares(before),
                "current": shares(after),
                **detail,
            }
        )
    old, new = confidences(reference), confidences(current)
    gap, p = ks(old, new)
    results.append(
        {
            "feature": "confidence",
            "test": "ks",
            "score": round(gap, 4),
            "p_value": p,
            "limit": KS_P_LIMIT,
            "drifted": p < KS_P_LIMIT,
            "reference_mean": round(sum(old) / len(old), 4),
            "current_mean": round(sum(new) / len(new), 4),
            "sizes": [len(old), len(new)],
        }
    )
    return results


def described(path: Path, report: Report) -> Report:
    return {"file": path.name} | {k: report[k] for k in ("mode", "seed", "git_sha", "started_at")}


def main(argv: Sequence[str] | None = None) -> Path:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("reference", type=Path, help="a simulator result of normal traffic")
    parser.add_argument("current", type=Path, help="a simulator result of the traffic to check")
    parser.add_argument("--publish", action="store_true", help="send the scores to Prometheus")
    parser.add_argument("--out", type=Path, default=ROOT / "results" / "monitoring")
    args = parser.parse_args(argv)
    before, after = (json.loads(p.read_text(encoding="utf-8")) for p in (args.reference, args.current))
    features = compare(before["sessions"], after["sessions"])
    now = datetime.now(UTC)
    report = {
        "git_sha": os.getenv("GIT_SHA", "unknown"),
        "created_at": now.isoformat(timespec="seconds"),
        "reference": described(args.reference, before),
        "current": described(args.current, after),
        "drifted": any(f["drifted"] for f in features),
        "features": features,
    }
    args.out.mkdir(parents=True, exist_ok=True)
    path: Path = args.out / f"{now.strftime('%Y%m%dT%H%M%SZ')}_drift_{after['mode']}.json"
    path.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    for f in features:
        p = f" (p={f['p_value']:.2g})" if "p_value" in f else ""
        print(f"{f['feature']:18} {f['test']:3} {f['score']:.3f}{p}  {'DRIFT' if f['drifted'] else 'ok'}")
    if args.publish:
        providers = setup_telemetry("drift-test")
        if not providers:
            parser.error("--publish needs OTEL_EXPORTER_OTLP_ENDPOINT")
        for f in features:
            drift_score(f["feature"], f["test"], f["score"], f["drifted"])
        providers.flush()
    print(f"Saved to {path}")
    return path


if __name__ == "__main__":
    main()
