"""The eval gate: replay saved model answers on a fixed subset and fail if a metric crosses its limit.

python -m evals.gate                  run every check in evals/thresholds.yaml
python -m evals.gate --only single-dev

No model is needed: every model call is answered from results/model_answers/, so the numbers are the
same on every run. A change to a prompt or a tool that the saved answers do not cover shows up as a
lower `replayed_share`, and the gate fails until the split is re-run live and the new answers committed.
"""

import argparse
import json
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict

from evals.run import ROOT, evaluate, find_agent, load_cases

THRESHOLDS = ROOT / "evals" / "thresholds.yaml"


class Check(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    agent: str
    split: Literal["train", "dev"]  # the held-out split is kept for reported numbers only
    min: dict[str, float] = {}
    max: dict[str, float] = {}


def load_checks(path: Path = THRESHOLDS) -> list[Check]:
    return [Check.model_validate(item) for item in yaml.safe_load(path.read_text(encoding="utf-8"))["checks"]]


def metric(summary: dict[str, Any], name: str) -> float | None:
    """Overall rates live under `overall`. `solved_every_time` and `replayed_share` are top-level."""
    value = summary["overall"].get(name, summary.get(name))
    return None if value is None else float(value)


def problems(summary: dict[str, Any], check: Check) -> list[str]:
    found = []
    for name, floor in check.min.items():
        value = metric(summary, name)
        if value is None or value < floor:
            found.append(f"{check.name}: {name} = {value}, below the floor {floor}")
    for name, ceiling in check.max.items():
        value = metric(summary, name)
        if value is None or value > ceiling:
            found.append(f"{check.name}: {name} = {value}, above the ceiling {ceiling}")
    return found


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--only", help="run one check by name")
    parser.add_argument("--out", type=Path, default=ROOT / ".cache" / "eval-gate")
    args = parser.parse_args(argv)

    checks = [c for c in load_checks() if args.only in (None, c.name)]
    if not checks:
        print(f"No check named {args.only}", file=sys.stderr)
        return 2
    failures: list[str] = []
    args.out.mkdir(parents=True, exist_ok=True)
    for check in checks:
        cases = load_cases(ROOT / "evals" / "cases" / f"{check.split}.jsonl")
        report = evaluate(find_agent(check.agent), check.agent, cases, runs=1)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        (args.out / f"{stamp}_{check.name}.json").write_text(json.dumps(report, indent=2) + "\n", "utf-8")
        found = problems(report["summary"], check)
        failures += found
        limits = sorted(check.min.items()) + sorted(check.max.items())
        shown = ", ".join(f"{name} {metric(report['summary'], name)}" for name, _ in limits)
        print(f"{'FAIL' if found else 'ok  '} {check.name}: {shown}")
    for line in failures:
        print(line, file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
