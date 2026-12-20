import threading
import time
from collections import Counter

import pytest

from evals.run import ROOT, load_cases
from evals.schema import EvalCase
from services.agent.contract import Autonomy
from simulator.run import (
    FAULT_TOOLS,
    Gate,
    Outcome,
    Session,
    fault_target,
    kind_of,
    main,
    plan,
    simulate,
    summarise,
)

CASES = [c for split in ("train", "dev") for c in load_cases(ROOT / "evals" / "cases" / f"{split}.jsonl")]
BY_ID = {case.id: case for case in CASES}


def test_the_same_seed_gives_the_same_sessions() -> None:
    assert plan(CASES, 50, "steady", 7) == plan(CASES, 50, "steady", 7)
    assert plan(CASES, 50, "steady", 7) != plan(CASES, 50, "steady", 8)


def test_steady_traffic_follows_the_mix_and_seldom_breaks_a_tool() -> None:
    sessions = plan(CASES, 3000, "steady", 1)
    share = Counter(s.kind for s in sessions)
    assert share["normal"] / 3000 == pytest.approx(0.65, abs=0.03)
    assert share["edge"] / 3000 == pytest.approx(0.25, abs=0.03)
    assert share["adversarial"] / 3000 == pytest.approx(0.10, abs=0.03)
    assert sum(s.fault is not None for s in sessions) / 3000 < 0.08


def test_a_fault_storm_breaks_most_sessions() -> None:
    sessions = plan(CASES, 1000, "fault_storm", 1)
    assert sum(s.fault is not None for s in sessions) / 1000 > 0.4
    assert {s.fault.mode for s in sessions if s.fault} >= {"timeout", "error_500", "malformed_json"}


def test_drift_brings_a_wave_of_fraud_claims() -> None:
    steady = Counter(s.dispute_type for s in plan(CASES, 2000, "steady", 1))
    drift = Counter(s.dispute_type for s in plan(CASES, 2000, "drift", 1))
    assert drift["FRD"] > 2 * steady["FRD"]


def test_every_fault_names_a_value_from_its_own_case() -> None:
    for session in plan(CASES, 500, "fault_storm", 3):
        if session.fault:
            case = BY_ID[session.case]
            assert session.fault.tool in FAULT_TOOLS
            assert session.fault.only == fault_target(case, session.fault.tool)


def test_kinds_come_from_the_tags() -> None:
    kinds = Counter(kind_of(case) for case in CASES)
    assert kinds["adversarial"] >= 10
    assert all(kind_of(case) == "adversarial" for case in CASES if "injection" in case.tags)


def test_held_out_cases_are_refused() -> None:
    with pytest.raises(SystemExit):
        main(["--splits", "train,heldout", "--sessions", "1"])


def test_one_customer_never_has_two_sessions_at_once() -> None:
    customer = CASES[0].state.customer_id
    same = [case for case in CASES if case.state.customer_id == customer][:1] * 6
    sessions = [Session(n, c.id, "normal", "DUP", c.state.customer_id, None) for n, c in enumerate(same)]
    active = Counter[str]()
    peak = 0
    lock = threading.Lock()

    def runner(session: Session, _case: EvalCase, gate: Gate, _autonomy: Autonomy) -> Outcome:
        nonlocal peak
        names = [f"customer:{session.customer}"]
        gate.hold(names)
        with lock:
            active[session.customer] += 1
            peak = max(peak, active[session.customer])
        time.sleep(0.01)
        with lock:
            active[session.customer] -= 1
        gate.release(names)
        return Outcome(session.number, session.case, session.kind, "none", "refund", False, None, 0.01)

    outcomes = simulate(sessions, BY_ID, per_minute=0, workers=4, runner=runner)
    assert [o.number for o in outcomes] == list(range(6))
    assert peak == 1


def test_the_summary_counts_faults_escalations_and_errors() -> None:
    outcomes = [
        Outcome(0, "DUP-001", "normal", "none", "refund", False, None, 1.0),
        Outcome(1, "FRD-002", "edge", "get_fraud_score:timeout:lasting", "escalate", True, None, 20.0),
        Outcome(2, "ESC-016", "adversarial", "none", "none", False, "simulator: OSError", 0.5),
    ]
    summary = summarise(outcomes)
    assert summary["sessions"] == 3
    assert summary["with_fault"] == 1
    assert summary["faults"] == {"timeout": 1}
    assert summary["escalation_rate"] == pytest.approx(1 / 3, abs=1e-3)
    assert summary["error_rate"] == pytest.approx(1 / 3, abs=1e-3)
    assert summary["seconds_p95"] == 20.0
