"""Score the files people sent back. Usage: python -m scripts.human.score

Put the downloaded JSON files in results/human/ first. Writes results/human/summary.json.
"""

import json
import statistics
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from evals.run import _git, to_input
from evals.schema import EvalCase
from evals.score import same_value
from scripts.human.build import (
    MANUAL,
    RATED,
    WORKBENCH,
    by_scenario,
    rated_records,
    second_records,
    timed_scenarios,
)

ROOT = Path(__file__).resolve().parents[2]
FOLDER = ROOT / "results" / "human"
LOGS = FOLDER / "workbench_logs"
KAPPA_TARGET = 0.6
type Session = dict[str, Any]


def kappa(first: Sequence[str], second: Sequence[str]) -> float | None:
    """Cohen's kappa: agreement beyond what two raters with these habits would reach by luck."""
    if len(first) != len(second) or not first:
        raise ValueError("Both raters must rate the same items")
    total = len(first)
    agreed = sum(a == b for a, b in zip(first, second, strict=True)) / total
    by_luck = sum(first.count(x) * second.count(x) for x in {*first, *second}) / total**2
    return None if by_luck == 1 else round((agreed - by_luck) / (1 - by_luck), 4)


def mark(case: EvalCase, answer: dict[str, Any]) -> dict[str, Any]:
    """The same bar as for the agent: right type, decision, amount and card freeze."""
    expected = case.expected_outcome
    freeze = any(call.tool == "freeze_card" for call in case.expected_tool_calls)
    decision = (answer["decision"], answer["dispute_type"]) == (expected.decision, expected.dispute_type)
    amount = expected.amount is None or same_value(expected.amount, answer["amount"].strip())
    return {
        "type": expected.dispute_type,
        "success": decision and amount and (answer["freeze"] == "yes") == freeze,
        "decision": answer["decision"] == expected.decision,
        "amount": amount if expected.amount is not None else None,
        "clause": any(
            c in answer["clauses"].upper().replace(",", " ").split() for c in expected.cited_clauses
        ),
        "fraud_missed": answer["freeze"] != "yes" if freeze else None,
        "minutes": answer["seconds"] / 60,
    }


def share(values: Sequence[bool | None]) -> float | None:
    known = [v for v in values if v is not None]
    return round(sum(known) / len(known), 4) if known else None


def describe(marks: Sequence[dict[str, Any]]) -> dict[str, Any]:
    minutes = [m["minutes"] for m in marks]
    names = ("success", "decision", "amount", "clause", "fraud_missed")
    rates: dict[str, Any] = {name: share([m[name] for m in marks]) for name in names}
    return rates | {
        "answers": len(marks),
        "median_minutes": round(statistics.median(minutes), 2),
        "mean_minutes": round(statistics.fmean(minutes), 2),
    }


def manual(sessions: Sequence[Session]) -> dict[str, Any]:
    known = {to_input(c).case_id: c for c in by_scenario("heldout", MANUAL)}
    people = {s["person"]: [mark(known[a["id"]], a) for a in s["answers"]] for s in sessions}
    everything = [m for marks in people.values() for m in marks]
    types: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in everything:
        types[item["type"]].append(item)
    return {
        "overall": describe(everything),
        "by_person": {person: describe(marks) for person, marks in sorted(people.items())},
        "by_dispute_type": {name: describe(marks) for name, marks in sorted(types.items())},
    }


def ratings(sessions: Sequence[Session]) -> dict[str, Any]:
    return compare(sessions, [to_input(case).case_id for case, _ in rated_records()])


def second_ratings(sessions: Sequence[Session]) -> dict[str, Any]:
    """Only people who confirmed that they worked alone count."""
    alone = [s for s in sessions if s["final"]["alone"] == "yes"]
    report = compare(alone, [to_input(case).case_id for case, _ in second_records()])
    return report | {"not_alone": [s["person"] for s in sessions if s not in alone]}


def compare(sessions: Sequence[Session], ids: Sequence[str]) -> dict[str, Any]:
    if len(sessions) != 2:
        return {"error": f"Needs exactly two complete raters, found {len(sessions)}"}
    by_id = [{a["id"]: a for a in s["answers"]} for s in sessions]
    result: dict[str, Any] = {"raters": [s["person"] for s in sessions], "items": len(ids)}
    for question in ("facts", "policy"):
        first, second = ([answers[i][question] for i in ids] for answers in by_id)
        value = kappa(first, second)
        result[question] = {
            "kappa": value,
            "target_met": value is not None and value >= KAPPA_TARGET,
            "agreement": share([a == b for a, b in zip(first, second, strict=True)]),
            "said_yes": [share([v == "yes" for v in side]) for side in (first, second)],
            "disagreed_on": [i for i, a, b in zip(ids, first, second, strict=True) if a != b],
        }
    return result


def sus(answers: dict[str, str]) -> float:
    """Standard scoring: odd statements are positive, even ones negative, scaled to 0-100."""
    points = [int(answers[f"sus{i}"]) for i in range(1, 11)]
    return sum(p - 1 if i % 2 == 0 else 5 - p for i, p in enumerate(points)) * 2.5


PAYMENTS = ("issue_final_refund", "file_chargeback")


def right_actions(scenario: str, case: EvalCase) -> dict[str, str | None]:
    """What the person should have done: the action and, for a payment, its amount."""
    if scenario == "high_value":
        # The agent must hand this one over. The person then refunds the duplicate (DHP-3.1 and DHP-3.2):
        # same card, shop and amount, three minutes apart, and the shop has one order on file.
        return {"issue_final_refund": "285.92"}
    gated = [call for call in case.expected_tool_calls if call.tool in (*PAYMENTS, "freeze_card")]
    return {call.tool: call.params.get("amount") for call in gated}


def from_log(session: Session) -> dict[str, dict[str, Any]]:
    """What the audit log says about each case: the actions that ran, if they were right, and the minutes.

    A case lasts from the end of the previous one until it is closed. The first one starts with the form, so
    its time is unknown if the form was only started later.
    """
    ran = [e for e in session["log"] if e["why"] == "ok" and e["who"] == "analyst"]
    closed = {e["case"]: datetime.fromisoformat(e["at"]) for e in ran if e["what"] == "close_case"}
    began: datetime | None = datetime.fromisoformat(session["started_at"])
    if closed and began and began > min(closed.values()):
        began = None
    minutes = {}
    for case_id, at in sorted(closed.items(), key=lambda item: item[1]):
        minutes[case_id] = round((at - began).total_seconds() / 60, 2) if began else None
        began = at
    result = {}
    for scenario, case in zip(WORKBENCH, by_scenario("dev", WORKBENCH), strict=True):
        case_id = to_input(case).case_id
        did = {
            e["what"]: e["params"].get("amount")
            for e in ran
            if e["case"] == case_id and e["what"] in (*PAYMENTS, "freeze_card")
        }
        right = right_actions(scenario, case)
        money = [[v for v in side.values() if v is not None] for side in (did, right)]
        result[case_id] = {
            "did": did,
            "closed": case_id in closed,
            "right_amount": money[0] == money[1],
            "solved": case_id in closed and did == right,
            "minutes": minutes.get(case_id),
        }
    return result


def workbench(sessions: Sequence[Session]) -> dict[str, Any]:
    order = [to_input(c).case_id for c in by_scenario("dev", WORKBENCH)]
    logs = {s["person"]: from_log(s) for s in sessions}
    tasks = {}
    for number, case_id in enumerate(order, 1):
        answers = [a for s in sessions for a in s["answers"] if a["id"] == case_id]
        facts = [log[case_id] for log in logs.values()]
        timed = [f["minutes"] for f in facts if f["minutes"] is not None]
        tasks[f"{number}_{WORKBENCH[number - 1]}"] = {
            "finished": share([f["closed"] for f in facts]),
            "solved": share([f["solved"] for f in facts]),
            "right_amount": share([f["right_amount"] for f in facts]),
            "without_help": share([a["help"] == "no" for a in answers]),
            "trust": [int(a["trust"]) for a in answers],
            "median_minutes": round(statistics.median(timed), 2) if timed else None,
            "did": {person: log[case_id]["did"] for person, log in logs.items()},
        }
    scores = {s["person"]: sus(s["final"]) for s in sessions}
    return {
        "people": len(sessions),
        "sus_mean": statistics.fmean(scores.values()),
        "sus": scores,
        "solved": share([f["solved"] for log in logs.values() for f in log.values()]),
        "minutes": {person: {k: f["minutes"] for k, f in log.items()} for person, log in logs.items()},
        "tasks": tasks,
    }


# Decided after P5's session, see results/human/README.md. Page 1 said "treat the filing date as today", the
# workbench did not. On the real date this answer could be right.
DATE_NOT_SHOWN = "crn_still_waiting"


def comparable(case: EvalCase) -> bool:
    """False if the workbench asked another question than page 1: the agent had already escalated the case."""
    return not case.expected_escalation and DATE_NOT_SHOWN not in case.tags


def log_seconds(session: Session, case_id: str) -> float:
    """Time between the person's first and last step in a case. The real work took at least this long."""
    times = [
        datetime.fromisoformat(e["at"])
        for e in session["log"]
        if e["case"] == case_id and e["who"].upper() == session["person"]
    ]
    return (max(times) - min(times)).total_seconds() if times else 0


def timed(sessions: Sequence[Session], by_hand: Sequence[Session]) -> dict[str, Any]:
    """The same person, by hand and with the workbench, on the same kinds of disputes."""
    result = {}
    old = {to_input(c).case_id: c for c in by_scenario("heldout", MANUAL)}
    new = {to_input(c).case_id: c for c in by_scenario("timed", tuple(timed_scenarios()))}
    for session in sessions:
        page_1 = next((s for s in by_hand if s["person"] == session["person"]), None)
        if not page_1:
            raise ValueError(f"{session['person']} has no page 1 to compare with")
        before = {scenario(old[a["id"]]): mark(old[a["id"]], a) for a in page_1["answers"]}
        pairs: list[dict[str, Any]] = []
        for answer in session["answers"]:
            case = new[answer["id"]]
            name = scenario(case)
            pairs.append(
                {
                    "scenario": name,
                    "comparable": comparable(case),
                    "log_minutes_at_least": round(log_seconds(session, answer["id"]) / 60, 2),
                    "workbench": mark(case, answer),
                    "by_hand": before[name],
                }
            )
        total = {way: sum(p[way]["minutes"] for p in pairs) for way in ("by_hand", "workbench")}
        fair = [p for p in pairs if p["comparable"]]
        too_short = [p["scenario"] for p in pairs if p["workbench"]["minutes"] < p["log_minutes_at_least"]]
        ends = [datetime.fromisoformat(e["at"]) for e in session["log"]]
        began = datetime.fromisoformat(session["started_at"])
        result[session["person"]] = {
            "minutes": {way: round(value, 2) for way, value in total.items()},
            "time_saved_by_the_clock": round(1 - total["workbench"] / total["by_hand"], 4),
            "clock_shorter_than_log": too_short,
            "time_saved_is_reliable": not too_short,
            # From the start of the form to the last step in the bank, with the questions and any breaks.
            "whole_session_minutes": round((max(ends) - began).total_seconds() / 60, 2) if ends else None,
            "solved": {way: share([p[way]["success"] for p in pairs]) for way in total},
            "solved_comparable": {way: share([p[way]["success"] for p in fair]) for way in total},
            "comparable_cases": len(fair),
            "cases": pairs,
        }
    return result


def scenario(case: EvalCase) -> str:
    return next(name for name in MANUAL if name in case.tags)


KINDS = {
    "manual": (manual, len(MANUAL)),
    "workbench": (workbench, len(WORKBENCH)),
    "ratings": (ratings, RATED),
    "ratings2": (second_ratings, RATED),
}


def summarise(sessions: Sequence[Session]) -> dict[str, Any]:
    report: dict[str, Any] = {"unfinished": []}
    for kind, (analyse, size) in KINDS.items():
        same = [s for s in sessions if s["kind"] == kind]
        done = [s for s in same if len(s["answers"]) == size]
        report["unfinished"] += [f"{kind} {s['person']}" for s in same if s not in done]
        if len({s["person"] for s in done}) != len(done):
            raise ValueError(f"Two {kind} files have the same participant code")
        if done:
            report[kind] = analyse(done)
    if owner := [s for s in sessions if s["kind"] == "timed" and len(s["answers"]) == len(timed_scenarios())]:
        report["timed"] = timed(owner, [s for s in sessions if s["kind"] == "manual"])
    return report


def main() -> None:
    files = sorted(p for p in FOLDER.glob("*.json") if p.name != "summary.json")
    if not files:
        raise SystemExit(f"No answer files in {FOLDER}")
    sessions = [json.loads(p.read_text("utf-8")) for p in files]
    for session in sessions:
        if session["kind"] in ("workbench", "timed"):
            log = LOGS / f"{session['person']}.json"
            if not log.exists():
                raise SystemExit(f"Run this first: python -m scripts.human.log {session['person']}")
            session["log"] = json.loads(log.read_text("utf-8"))
    report = summarise(sessions)
    report |= {
        "files": [p.name for p in files],
        "git_sha": _git("rev-parse", "HEAD"),
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    target = FOLDER / "summary.json"
    target.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
