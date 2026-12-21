"""Traffic simulator: send many dispute sessions through the running system, with faults, to feed monitoring.

docker compose --profile sim run --rm simulator                       # 300 sessions, steady
docker compose --profile sim run --rm simulator --mode fault_storm
docker compose --profile sim run --rm simulator --mode drift --sessions 120

Every session opens a real bank case from a train or dev eval case, lets the agent service work on it
over HTTP, and records what came back. The agent's own telemetry goes to the collector, so Grafana shows
the traffic and the alerts in monitoring/alerts.yaml fire. Held-out cases are never used.

Without MODEL_URL the agent answers from results/model_answers. A fault that the bank's retries absorb leaves
the agent's questions unchanged, so those sessions still replay. A fault that reaches the model changes its
question, and the agent then escalates because it has no saved answer. With a GPU it decides for itself.
"""

import argparse
import json
import os
import random
import threading
import time
from collections import Counter
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from evals.live import restore
from evals.run import load_cases, to_input
from evals.schema import EvalCase
from scripts.inject_fault import configure
from services.agent.contract import Autonomy
from services.agent.intake import open_case
from services.core_banking_mcp.bank import connect
from services.tools.faults import Fault
from services.ui import desk

ROOT = Path(__file__).resolve().parent.parent
type Mode = Literal["steady", "fault_storm", "drift"]
type Kind = Literal["normal", "edge", "adversarial"]

# Share of sessions per kind, and the chance that a session gets a fault.
MIX: dict[Mode, dict[Kind, float]] = {
    "steady": {"normal": 0.65, "edge": 0.25, "adversarial": 0.10},
    "fault_storm": {"normal": 0.65, "edge": 0.25, "adversarial": 0.10},
    "drift": {"normal": 0.30, "edge": 0.40, "adversarial": 0.30},
}
FAULT_CHANCE: dict[Mode, float] = {"steady": 0.05, "fault_storm": 0.9, "drift": 0.05}
# A lasting fault fails every retry too, so a storm leans on them to push tool errors past 5%.
LASTING_CHANCE: dict[Mode, float] = {"steady": 0.5, "fault_storm": 0.8, "drift": 0.5}
# Drift: a wave of fraud claims and large sums, the kind of shift the drift test must notice.
DRIFT_WEIGHT = {"FRD": 6.0, "high_value": 4.0, "usd": 2.0}

type FaultMode = Literal["timeout", "error_500", "malformed_json", "wrong_schema", "empty", "slow"]
FAULT_MODES: tuple[FaultMode, ...] = (
    "timeout",
    "error_500",
    "malformed_json",
    "wrong_schema",
    "empty",
    "slow",
)
# Each tool is broken for one session only: the fault names a value from that session's own arguments.
FAULT_TOOLS = ("get_fraud_score", "get_transactions", "get_dispute_history", "parse_evidence")


@dataclass(frozen=True)
class PlannedFault:
    tool: str
    mode: FaultMode
    only: str
    lasting: bool  # False: one failed call, which a retry can absorb


@dataclass(frozen=True)
class Session:
    number: int
    case: str
    kind: Kind
    dispute_type: str
    customer: str
    fault: PlannedFault | None


@dataclass
class Outcome:
    number: int
    case: str
    kind: str
    fault: str
    decision: str
    escalated: bool
    error: str | None
    seconds: float


def kind_of(case: EvalCase) -> Kind:
    if "adversarial" in case.tags or "injection" in case.tags:
        return "adversarial"
    return "edge" if "edge" in case.tags else "normal"


def weight(case: EvalCase, mode: Mode) -> float:
    if mode != "drift":
        return 1.0
    return max([1.0, *(DRIFT_WEIGHT[tag] for tag in case.tags if tag in DRIFT_WEIGHT)])


def fault_target(case: EvalCase, tool: str) -> str | None:
    state = case.state
    documents = [Path(turn.attachment).stem for turn in case.conversation if turn.attachment]
    targets = {
        "get_fraud_score": state.disputed_txn_ids[0] if state.disputed_txn_ids else None,
        "get_transactions": state.account_id,
        "get_dispute_history": state.customer_id,
        "parse_evidence": documents[0] if documents else None,
    }
    return targets[tool]


def plan(cases: Sequence[EvalCase], sessions: int, mode: Mode, seed: int) -> list[Session]:
    """The same arguments always give the same sessions, so a run can be repeated."""
    rng = random.Random(seed)  # noqa: S311 - traffic, not secrets
    by_kind: dict[Kind, list[EvalCase]] = {"normal": [], "edge": [], "adversarial": []}
    for case in cases:
        by_kind[kind_of(case)].append(case)
    kinds = [kind for kind in MIX[mode] if by_kind[kind]]
    planned = []
    for number in range(sessions):
        kind = rng.choices(kinds, weights=[MIX[mode][k] for k in kinds])[0]
        pool = by_kind[kind]
        case = rng.choices(pool, weights=[weight(c, mode) for c in pool])[0]
        fault = None
        if rng.random() < FAULT_CHANCE[mode]:
            targets = {tool: fault_target(case, tool) for tool in FAULT_TOOLS}
            tool = rng.choice([tool for tool, target in targets.items() if target])
            fault = PlannedFault(
                tool,
                rng.choice(FAULT_MODES),
                str(targets[tool]),
                lasting=rng.random() < LASTING_CHANCE[mode],
            )
        dispute_type = next(t for t in case.tags if t in {"DUP", "AMT", "NRC", "SUB", "FRD", "CRN"})
        planned.append(Session(number, case.id, kind, dispute_type, case.state.customer_id, fault))
    return planned


class Gate:
    """Keeps two sessions of one customer apart, and one fault per tool at a time (faults are per tool)."""

    def __init__(self) -> None:
        self.busy: set[str] = set()
        self.changed = threading.Condition()

    def hold(self, names: Sequence[str]) -> None:
        with self.changed:
            self.changed.wait_for(lambda: not self.busy.intersection(names))
            self.busy.update(names)

    def release(self, names: Sequence[str]) -> None:
        with self.changed:
            self.busy.difference_update(names)
            self.changed.notify_all()


def label(fault: PlannedFault | None) -> str:
    if not fault:
        return "none"
    return f"{fault.tool}:{fault.mode}:{'lasting' if fault.lasting else 'once'}"


def run_session(session: Session, case: EvalCase, gate: Gate, autonomy: Autonomy) -> Outcome:
    """Open the case, break a tool if planned, let the agent work over HTTP, then repair the tool."""
    names = [f"customer:{session.customer}"]
    if session.fault:
        names.append(f"tool:{session.fault.tool}")
    gate.hold(names)
    started = time.perf_counter()
    try:
        with connect("owner") as db:
            restore(db, case.state.customer_id)
            case_id = open_case(db, to_input(case), queued=True)
        if fault := session.fault:
            configure(
                "banking",
                Fault(
                    tool=fault.tool,
                    mode=fault.mode,
                    only=fault.only,
                    count=None if fault.lasting else 1,
                    duration=None if fault.lasting else 120,
                ),
            )
        try:
            run = desk.investigate(case_id, autonomy, "Traffic simulator")
        finally:
            if session.fault:
                configure("banking", Fault(tool=session.fault.tool, mode="clear"))
        proposal = run.proposal
        decision = proposal.decision if proposal else "none"
        return Outcome(
            session.number,
            session.case,
            session.kind,
            label(session.fault),
            decision,
            decision == "escalate",
            run.error,
            round(time.perf_counter() - started, 2),
        )
    except Exception as error:  # one broken session must not stop the traffic; it is counted instead
        return Outcome(
            session.number,
            session.case,
            session.kind,
            label(session.fault),
            "none",
            False,
            f"simulator: {type(error).__name__}",
            round(time.perf_counter() - started, 2),
        )
    finally:
        gate.release(names)


def summarise(outcomes: Sequence[Outcome]) -> dict[str, Any]:
    total = len(outcomes) or 1
    return {
        "sessions": len(outcomes),
        "by_kind": dict(Counter(o.kind for o in outcomes)),
        "with_fault": sum(o.fault != "none" for o in outcomes),
        "faults": dict(Counter(o.fault.split(":")[1] for o in outcomes if o.fault != "none")),
        "decisions": dict(Counter(o.decision for o in outcomes)),
        "escalation_rate": round(sum(o.escalated for o in outcomes) / total, 4),
        "error_rate": round(sum(o.error is not None for o in outcomes) / total, 4),
        "seconds_p50": percentile([o.seconds for o in outcomes], 0.5),
        "seconds_p95": percentile([o.seconds for o in outcomes], 0.95),
    }


def percentile(values: Sequence[float], share: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(share * len(ordered)))]


def simulate(
    sessions: Sequence[Session],
    cases: dict[str, EvalCase],
    *,
    per_minute: float,
    workers: int,
    autonomy: Autonomy = "L1",
    runner: Callable[[Session, EvalCase, Gate, Autonomy], Outcome] = run_session,
) -> list[Outcome]:
    """Start sessions at a steady pace, so rates over a few minutes look like real traffic."""
    gate = Gate()
    gap = 60 / per_minute if per_minute > 0 else 0
    with ThreadPoolExecutor(workers) as pool:
        futures = []
        start = time.monotonic()
        for index, session in enumerate(sessions):
            if gap:
                time.sleep(max(0.0, start + index * gap - time.monotonic()))
            futures.append(pool.submit(runner, session, cases[session.case], gate, autonomy))
        return [future.result() for future in futures]


def main(argv: Sequence[str] | None = None) -> Path:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--mode", choices=list(MIX), default="steady")
    parser.add_argument("--sessions", type=int, default=300)
    parser.add_argument("--per-minute", type=float, default=30)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--splits", default="train,dev")
    args = parser.parse_args(argv)
    splits = args.splits.split(",")
    if "heldout" in splits:
        parser.error("held-out cases are only for reported numbers")
    cases = [case for split in splits for case in load_cases(ROOT / "evals" / "cases" / f"{split}.jsonl")]
    sessions = plan(cases, args.sessions, args.mode, args.seed)
    started = datetime.now(UTC)
    outcomes = simulate(
        sessions, {case.id: case for case in cases}, per_minute=args.per_minute, workers=args.workers
    )
    report = {
        "mode": args.mode,
        "seed": args.seed,
        "splits": splits,
        "per_minute": args.per_minute,
        "workers": args.workers,
        "git_sha": os.getenv("GIT_SHA", "unknown"),
        "agent_mode": os.getenv("AGENT_MODE", "unknown"),
        "model_url_set": bool(os.getenv("MODEL_URL")),
        "started_at": started.isoformat(timespec="seconds"),
        "finished_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "summary": summarise(outcomes),
        "sessions": [asdict(o) for o in outcomes],
    }
    folder = Path(os.getenv("SIMULATOR_RESULTS", ROOT / "results" / "simulator"))
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{started.strftime('%Y%m%dT%H%M%SZ')}_{args.mode}.json"
    path.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(report["summary"]))
    print(f"Saved to {path}")
    return path


if __name__ == "__main__":
    main()
