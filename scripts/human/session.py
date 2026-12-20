"""Prepare the workbench for one participant. Run it before every person: see docs/human_tests/README.md.

docker compose --profile session run --build --rm session [python -m scripts.human.session timed]

It takes the old cases out of the queue, opens the five test cases again on an untouched account and lets the
agent work on all except the first, which the participant starts. The last case has a broken fraud service.
With `timed` it opens the five cases for timing P5 instead: the agent has finished all, and nothing is broken.
"""

import sys

from evals.live import restore
from evals.run import to_input
from scripts.human.build import WORKBENCH, by_scenario, timed_scenarios
from scripts.inject_fault import configure
from services.agent.contract import CaseInput
from services.agent.intake import open_case
from services.core_banking_mcp.bank import connect
from services.tools.faults import Fault
from services.ui import desk

# Scenario: (status on the screen, actions that wait for the participant).
EXPECTED = {
    "dup_clear": ("new", 0),
    "crn_part_credited": ("waiting", 1),
    "frd_clear": ("waiting", 2),
    "high_value": ("escalated", 0),
    "nrc_merchant_silent": ("escalated", 0),
}


def open_cases(split: str, names: tuple[str, ...]) -> tuple[dict[str, CaseInput], dict[str, str]]:
    cases = {name: to_input(case) for name, case in zip(names, by_scenario(split, names), strict=True)}
    configure("banking", Fault(mode="clear"))
    opened = {}
    with connect("owner") as db:
        db.execute("UPDATE cases SET queued=false WHERE queued")
        for name, case in cases.items():
            restore(db, case.customer_id)
            opened[name] = open_case(db, case, queued=True)
    return cases, opened


def prepare_timed() -> None:
    """Prints nothing about the cases, because P5 may read this screen."""
    _, opened = open_cases("timed", tuple(timed_scenarios()))
    for case_id in opened.values():
        if error := desk.investigate(case_id, "L1", "Test organiser").error:
            raise SystemExit(
                f"Not ready: the agent could not work on a case ({error}). Do not start the test."
            )


def prepare() -> dict[str, desk.QueueRow]:
    cases, opened = open_cases("dev", WORKBENCH)
    silent = cases["nrc_merchant_silent"].disputed_txn_ids[0]
    # It stays broken for this one purchase, so the other cases are not affected.
    configure("banking", Fault(tool="get_fraud_score", mode="error_500", only=silent))
    for name, case_id in opened.items():
        if EXPECTED[name][0] != "new":
            desk.investigate(case_id, "L1", "Test organiser")
    rows = {row.case_id: row for row in desk.queue()}
    return {name: rows[case_id] for name, case_id in opened.items()}


def main() -> None:
    if sys.argv[1:] == ["timed"]:
        prepare_timed()
        print("Ready for the five timed cases. Sign in at http://127.0.0.1:8501 as P5.")
        return
    ready = prepare()
    for number, (name, row) in enumerate(ready.items(), 1):
        print(f"Task {number}: {row.label}, {desk_status(row)}")
        if (row.state, row.waiting) != EXPECTED[name]:
            raise SystemExit(f"Not ready: task {number} should be {EXPECTED[name]}. Do not start the test.")
    print("Ready. Sign in at http://127.0.0.1:8501 and hand over the mouse.")


def desk_status(row: desk.QueueRow) -> str:
    waiting = f", {row.waiting} waiting for approval" if row.waiting else ""
    return f"{row.state}{waiting}"


if __name__ == "__main__":
    main()
