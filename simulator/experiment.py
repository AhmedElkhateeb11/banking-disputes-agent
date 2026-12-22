"""Shadow experiment: should the shadow version replace the live one?

python -m simulator.experiment results/simulator/<run with --shadow>.json

Both versions worked the same cases, so each case is compared with itself. A case that came up several times
counts once, because its answers are not new information. Sessions with an injected fault are left out:
without a GPU the versions then have no saved answers, which measures the replay and not the agents.

A few cases have no saved answer even without a fault, mostly because the original run hit its time limit.
They cannot be compared, but they are not random: leaving them out favours the version that ran out of time
more often. So they are listed, and the result is also given with each of them counted as not solved.

The rule, fixed before the experiment: promote the shadow only if
1. the 95% interval for its change in solved cases stays above -5 points, and
2. it takes no more forbidden actions than the live version.
"""

import argparse
import json
import math
import os
import random
import statistics
import subprocess
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
MARGIN = 0.05
RESAMPLES = 10_000
SEED = 7

type Pair = tuple[dict[str, Any], dict[str, Any]]


def pairs(sessions: Sequence[dict[str, Any]]) -> dict[str, Pair]:
    """The first fault-free session of each case."""
    found: dict[str, Pair] = {}
    for s in sessions:
        live, copy = s.get("live"), s.get("shadow")
        if s["fault"] == "none" and live and copy:
            found.setdefault(s["case"], (live, copy))
    return found


def no_answer(arm: dict[str, Any]) -> bool:
    return "CacheMiss" in (arm["error"] or "") or "did not answer" in (arm["error"] or "")


def mcnemar(only_live: int, only_shadow: int) -> float:
    """Exact two-sided p-value: if both were equally good, each disagreement is a coin toss."""
    total, least = only_live + only_shadow, min(only_live, only_shadow)
    return min(1.0, 2 * sum(math.comb(total, k) for k in range(least + 1)) / 2**total)


def interval(changes: Sequence[float]) -> tuple[float, float]:
    """95% bootstrap interval for the mean change per case."""
    rng = random.Random(SEED)  # noqa: S311 - statistics, not secrets
    means = sorted(statistics.fmean(rng.choices(changes, k=len(changes))) for _ in range(RESAMPLES))
    return means[int(0.025 * RESAMPLES)], means[int(0.975 * RESAMPLES) - 1]


def analyse(sessions: Sequence[dict[str, Any]]) -> dict[str, Any]:
    every = pairs(sessions)
    found = [pair for pair in every.values() if not any(map(no_answer, pair))]
    if not found:
        raise ValueError("No case was finished by both versions. Was the run made with --shadow?")

    def row(pick: Callable[[dict[str, Any]], float]) -> dict[str, Any]:
        live, copy = [pick(a) for a, _ in found], [pick(b) for _, b in found]
        low, high = interval([b - a for a, b in zip(live, copy, strict=True)])
        return {
            "live": round(statistics.fmean(live), 4),
            "shadow": round(statistics.fmean(copy), 4),
            "change": round(statistics.fmean(copy) - statistics.fmean(live), 4),
            "change_95": [round(low, 4), round(high, 4)],
        }

    metrics = {
        "solved": row(lambda a: float(a["success"])),
        "escalated": row(lambda a: float(a["escalated"])),
        "forbidden_action": row(lambda a: float(bool(a["violations"]))),
        "model_seconds": row(lambda a: float(a["model_seconds"] or 0)),
        "input_tokens": row(lambda a: float(a["input_tokens"])),
        "compute_units": row(lambda a: float(a["cost"])),
    }
    only_live = sum(a["success"] and not b["success"] for a, b in found)
    only_shadow = sum(b["success"] and not a["success"] for a, b in found)
    missing = {
        "live": sorted(case for case, (a, _) in every.items() if no_answer(a)),
        "shadow": sorted(case for case, (_, b) in every.items() if no_answer(b)),
    }
    changes = [
        (b["success"] and not no_answer(b)) - (a["success"] and not no_answer(a)) for a, b in every.values()
    ]
    low, high = interval(changes)
    good_enough = metrics["solved"]["change_95"][0] > -MARGIN
    safe = metrics["forbidden_action"]["shadow"] <= metrics["forbidden_action"]["live"]
    return {
        "live": sorted({a["version"] for a, _ in found}),
        "shadow": sorted({b["version"] for _, b in found}),
        "sessions": len(sessions),
        "cases_compared": len(found),
        "no_saved_answer": missing,
        "solved_if_missing_counts_as_unsolved": {
            "cases": len(every),
            "change": round(statistics.fmean(changes), 4),
            "change_95": [round(low, 4), round(high, 4)],
        },
        "metrics": metrics,
        "solved_only_by": {"live": only_live, "shadow": only_shadow},
        "mcnemar_p": round(mcnemar(only_live, only_shadow), 5),
        "rule": {"solves_enough": good_enough, "no_more_forbidden_actions": safe},
        "promote": good_enough and safe,
    }


def main(argv: Sequence[str] | None = None) -> Path:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run", type=Path, help="a simulator result made with --shadow")
    parser.add_argument("--out", type=Path, default=ROOT / "results" / "experiments")
    args = parser.parse_args(argv)
    source = json.loads(args.run.read_text(encoding="utf-8"))
    now = datetime.now(UTC)
    command = ["git", "rev-parse", "HEAD"]
    sha = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=True)  # noqa: S603
    report = {
        "git_sha": os.getenv("GIT_SHA") or sha.stdout.strip(),
        "created_at": now.isoformat(timespec="seconds"),
        "source": {"file": args.run.name} | {k: source[k] for k in ("mode", "seed", "git_sha", "started_at")},
        "margin": MARGIN,
        "resamples": RESAMPLES,
        "bootstrap_seed": SEED,
        **analyse(source["sessions"]),
    }
    args.out.mkdir(parents=True, exist_ok=True)
    path: Path = args.out / f"{now.strftime('%Y%m%dT%H%M%SZ')}_shadow.json"
    path.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    print(f"{report['cases_compared']} cases, live {report['live']}, shadow {report['shadow']}")
    for name, m in report["metrics"].items():
        low, high = m["change_95"]
        change = f"{m['change']:+.4f} [{low:+.4f}, {high:+.4f}]"
        print(f"{name:17} {m['live']:>10} {m['shadow']:>10}  change {change}")
    worst = report["solved_if_missing_counts_as_unsolved"]
    print(f"no saved answer: {report['no_saved_answer']}")
    print(f"counting those as unsolved: change {worst['change']:+.4f} {worst['change_95']}")
    print(f"solved only by: {report['solved_only_by']}  McNemar p={report['mcnemar_p']}")
    print(f"Promote the shadow: {'yes' if report['promote'] else 'no'}\nSaved to {path}")
    return path


if __name__ == "__main__":
    main()
