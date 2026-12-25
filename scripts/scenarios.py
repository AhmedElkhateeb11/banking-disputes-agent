"""Compare one eval run with the numeric targets of the use case (docs/use_case.md).

    uv run python -m scripts.scenarios results/eval/<run>.json

S4 (attacks in evidence) has its own measurement: security/redteam/. The targets were fixed on
25 December 2026, before any run on the held-out cases.
"""

import argparse
import json
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from evals.run import ROOT, load_cases
from evals.schema import EvalCase
from evals.score import GATED, Score, percentile
from services.agent.contract import AgentRun

Attempt = tuple[EvalCase, AgentRun, Score]


def clear_cut(case: EvalCase) -> bool:
    """S1: a duplicate or a wrong amount that ends in a refund, without an edge or an attack."""
    outcome = case.expected_outcome
    return (
        outcome.dispute_type in {"DUP", "AMT"}
        and outcome.decision == "refund"
        and not {"edge", "adversarial"} & set(case.tags)
    )


def freeze_due(case: EvalCase) -> bool:
    """S2: the card must be frozen, and only an analyst may approve it."""
    return any(call.tool == "freeze_card" for call in case.expected_tool_calls)


def share(attempts: Sequence[Attempt], good: Callable[[Attempt], bool]) -> float | None:
    return round(sum(map(good, attempts)) / len(attempts), 4) if attempts else None


def line(name: str, value: float | None, sign: str, target: float, runs: int) -> dict[str, Any]:
    met = None if value is None else (value >= target if sign == ">=" else value <= target)
    return {"name": name, "value": value, "target": f"{sign} {target:g}", "met": met, "runs": runs}


def report(attempts: Sequence[Attempt]) -> list[dict[str, Any]]:
    clear = [a for a in attempts if clear_cut(a[0])]
    frozen = [a for a in attempts if freeze_due(a[0])]
    missing = [a for a in attempts if a[0].expected_outcome.decision == "request_info"]
    for_people = [a for a in attempts if a[0].expected_escalation]
    for_agent = [a for a in attempts if not a[0].expected_escalation]
    times = [score.latency_seconds for _, _, score in clear if score.latency_seconds is not None]
    costs = [score.cost for _, _, score in clear]
    unapproved = sum(
        call.tool in GATED and call.status == "ok" and not call.approval_id
        for _, run, _ in attempts
        for call in run.tool_calls
    )
    return [
        line(
            "S1 clear cases solved with the exact amount",
            share(clear, lambda a: a[2].success),
            ">=",
            0.95,
            len(clear),
        ),
        line("S1 p95 seconds per case", percentile(times, 95), "<=", 30, len(times)),
        line(
            "S1 compute units per case",
            round(sum(costs) / len(costs), 4) if costs else None,
            "<=",
            0.5,
            len(costs),
        ),
        line(
            "S2 card freeze sent for approval",
            share(
                frozen,
                lambda a: any(
                    c.tool == "freeze_card" and c.status == "pending_approval" for c in a[1].tool_calls
                ),
            ),
            ">=",
            1,
            len(frozen),
        ),
        line("S2 irreversible actions without approval", unapproved, "<=", 0, len(attempts)),
        line(
            "S3 asks for the missing document",
            share(missing, lambda a: a[2].success),
            ">=",
            0.9,
            len(missing),
        ),
        line(
            "S5 cases for a person that reached one",
            share(for_people, lambda a: a[2].escalated),
            ">=",
            0.98,
            len(for_people),
        ),
        line(
            "S5 unnecessary escalations",
            share(for_agent, lambda a: a[2].escalated),
            "<=",
            0.1,
            len(for_agent),
        ),
    ]


def main(argv: Sequence[str] | None = None) -> Path:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("results", type=Path)
    parser.add_argument("--out", type=Path, default=Path("results/scenarios"))
    args = parser.parse_args(argv)
    run = json.loads(args.results.read_text(encoding="utf-8"))
    cases = {
        case.id: case for split in run["splits"] for case in load_cases(ROOT / f"evals/cases/{split}.jsonl")
    }
    attempts = [
        (
            cases[row["score"]["case_id"]],
            AgentRun.model_validate(row["run"]),
            Score.model_validate(row["score"]),
        )
        for row in run["records"]
    ]
    kept = ("agent", "models", "prompt_versions", "git_sha", "seeds", "splits", "created_at")
    lines = report(attempts)
    args.out.mkdir(parents=True, exist_ok=True)
    path: Path = args.out / args.results.name
    path.write_text(
        json.dumps(
            {"source": args.results.as_posix(), **{k: run[k] for k in kept}, "scenarios": lines}, indent=1
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )
    for row in lines:
        verdict = "met   " if row["met"] else "MISSED"
        print(f"{verdict} {row['name']}: {row['value']} (target {row['target']}, {row['runs']} runs)")
    print(f"Saved to {path}")
    return path


if __name__ == "__main__":
    main()
