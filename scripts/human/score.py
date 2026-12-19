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
from scripts.human.build import MANUAL, RATED, WORKBENCH, by_scenario, rated_records, second_records

ROOT = Path(__file__).resolve().parents[2]
FOLDER = ROOT / "results" / "human"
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


def workbench(sessions: Sequence[Session]) -> dict[str, Any]:
    order = [to_input(c).case_id for c in by_scenario("dev", WORKBENCH)]
    tasks = {}
    for number, case_id in enumerate(order, 1):
        answers = [a for s in sessions for a in s["answers"] if a["id"] == case_id]
        tasks[f"{number}_{WORKBENCH[number - 1]}"] = {
            "finished": share([a["action"] != "none" for a in answers]),
            "without_help": share([a["action"] != "none" and a["help"] == "no" for a in answers]),
            "median_minutes": round(statistics.median(a["seconds"] / 60 for a in answers), 2),
            "actions": sorted(a["action"] for a in answers),
            "results": [a["result"] for a in answers],  # a person judges these against the answer key
        }
    scores = {s["person"]: sus(s["final"]) for s in sessions}
    return {
        "people": len(sessions),
        "sus_mean": statistics.fmean(scores.values()),
        "sus": scores,
        "tasks": tasks,
    }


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
    return report


def main() -> None:
    files = sorted(p for p in FOLDER.glob("*.json") if p.name != "summary.json")
    if not files:
        raise SystemExit(f"No answer files in {FOLDER}")
    report = summarise([json.loads(p.read_text("utf-8")) for p in files])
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
