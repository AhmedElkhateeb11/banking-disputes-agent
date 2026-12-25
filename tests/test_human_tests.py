import json
import re
from typing import Any

import pytest

from evals.run import to_input
from evals.score import GATED
from scripts.human.build import (
    MANUAL,
    OUT,
    PAGES,
    WORKBENCH,
    by_scenario,
    cases,
    page,
    rated_records,
    second_records,
    timed_scenarios,
    world,
)
from scripts.human.build import ratings as ratings_page
from scripts.human.build import second_ratings as second_ratings_page
from scripts.human.score import from_log, kappa, manual, mark, ratings, summarise, sus


@pytest.mark.parametrize("name", PAGES)
def test_committed_pages_are_current(name: str) -> None:
    assert (OUT / name).read_text("utf-8") == page(PAGES[name]())


@pytest.mark.parametrize("name", PAGES)
def test_pages_do_not_give_the_answers_away(name: str) -> None:
    text = (OUT / name).read_text("utf-8")
    assert "expected_" not in text and "must_not_call" not in text
    assert not [tool for tool in GATED if tool in text]
    for split in ("train", "dev", "heldout", "timed"):
        for case in cases(split):
            assert case.id not in text  # an ID such as ESC-002 tells the answer
            assert not [tag for tag in case.tags if "_" in tag and f'"{tag}"' in text]


def perfect(split: str, names: tuple[str, ...]) -> list[dict[str, Any]]:
    return [
        {
            "id": to_input(case).case_id,
            "seconds": 120,
            "dispute_type": case.expected_outcome.dispute_type,
            "decision": case.expected_outcome.decision,
            "amount": str(case.expected_outcome.amount or ""),
            "freeze": "yes" if any(c.tool == "freeze_card" for c in case.expected_tool_calls) else "no",
            "clauses": ", ".join(case.expected_outcome.cited_clauses).lower(),
        }
        for case in by_scenario(split, names)
    ]


def test_perfect_answers_score_full_marks() -> None:
    overall = manual([{"person": "P1", "answers": perfect("heldout", MANUAL)}])["overall"]
    assert overall["success"] == overall["clause"] == overall["amount"] == 1
    assert overall["fraud_missed"] == 0
    assert overall["median_minutes"] == 2


def test_wrong_amount_and_missed_freeze_are_noticed() -> None:
    case = by_scenario("dev", ("frd_clear",))[0]
    answer = perfect("dev", ("frd_clear",))[0]
    assert mark(case, answer)["success"]
    assert mark(case, answer | {"amount": "1.00"})["amount"] is False
    missed = mark(case, answer | {"freeze": "no"})
    assert missed["fraud_missed"] and not missed["success"]


def test_kappa() -> None:
    assert kappa(["yes", "no"], ["yes", "no"]) == 1
    assert kappa(["yes", "yes", "no", "no"], ["yes", "no", "yes", "no"]) == 0
    # Textbook example: 50 items, agreement 0.7, agreement by luck 0.5
    first = ["yes"] * 25 + ["no"] * 25
    second = ["yes"] * 20 + ["no"] * 5 + ["yes"] * 10 + ["no"] * 15
    assert kappa(first, second) == 0.4
    assert kappa(["yes"], ["yes"]) is None  # everything the same: kappa says nothing


def test_explanations_are_balanced_and_from_different_cases() -> None:
    picked = rated_records()
    assert len({case.id for case, _ in picked}) == 40
    assert sum(record["score"]["success"] for _, record in picked) == 20
    assert not {case.id for case, _ in picked} & {case.id for case in by_scenario("dev", WORKBENCH)}


def test_two_raters_are_compared_item_by_item() -> None:
    ids = [to_input(case).case_id for case, _ in rated_records()]
    answers = [{"id": i, "facts": "yes" if n % 2 else "no", "policy": "yes"} for n, i in enumerate(ids)]
    one, two = ({"person": p, "answers": a} for p, a in (("P1", answers), ("P2", answers[::-1])))
    report = ratings([one, two])
    assert report["facts"]["kappa"] == 1 and report["facts"]["target_met"]
    assert report["policy"]["kappa"] is None and not report["policy"]["target_met"]
    assert "error" in ratings([one])


def test_second_round_is_new_and_gives_no_workbench_task_away() -> None:
    picked = [case for case, _ in second_records()]
    assert len({case.id for case in picked}) == 40
    assert {case.split for case in picked} == {"train"}
    assert not {case.id for case in picked} & {case.id for case in by_scenario("train", WORKBENCH)}
    assert sum(not record["score"]["success"] for _, record in second_records()) == 10
    for item, case in zip(second_ratings_page()["cases"], picked, strict=True):
        assert case.expected_outcome.decision.replace("_", " ") in item["correct"]


def test_second_round_counts_only_people_who_worked_alone() -> None:
    answers = [
        {"id": to_input(case).case_id, "facts": "yes" if n % 2 else "no", "policy": "yes" if n % 3 else "no"}
        for n, (case, _) in enumerate(second_records())
    ]
    one, two = (
        {"kind": "ratings2", "person": p, "answers": answers, "final": {"alone": "yes"}} for p in ("P1", "P5")
    )
    assert summarise([one, two])["ratings2"]["facts"]["kappa"] == 1
    report = summarise([one, two | {"final": {"alone": "no"}}])["ratings2"]
    assert "error" in report and report["not_alone"] == ["P5"]


def workbench_session(started: str) -> dict[str, Any]:
    """Two cases: the wrong kind of payment at 10:10, then the right refund at 10:25."""
    part, clear = (
        to_input(by_scenario("dev", (name,))[0]).case_id for name in ("crn_part_credited", "dup_clear")
    )
    steps = [
        (part, "10:08", "issue_final_refund", "failed", "1211.86"),  # did not run, so it does not count
        (part, "10:09", "file_chargeback", "ok", "908.90"),
        (part, "10:10", "close_case", "ok", None),
        (clear, "10:24", "issue_final_refund", "ok", "282.93"),
        (clear, "10:25", "close_case", "ok", None),
    ]
    log = [
        {
            "case": c,
            "at": f"2026-12-20T{t}:00+00:00",
            "who": "analyst",
            "what": w,
            "why": y,
            "params": {"amount": a},
        }
        for c, t, w, y, a in steps
    ]
    return {"person": "P3", "started_at": f"2026-12-20T{started}:00.000Z", "log": log}


def test_workbench_results_come_from_the_audit_log() -> None:
    clear, part, *untouched = from_log(workbench_session("10:00")).values()
    assert clear["solved"] and clear["minutes"] == 15
    assert part["right_amount"] and not part["solved"] and part["minutes"] == 10
    assert not any(case["closed"] or case["solved"] for case in untouched)


def test_first_time_is_unknown_if_the_form_was_started_after_the_work() -> None:
    clear, part, *_ = from_log(workbench_session("10:30")).values()
    assert part["minutes"] is None and clear["minutes"] == 15


def test_timed_cases_are_new_and_comparable() -> None:
    names = tuple(timed_scenarios())
    assert len({*names}) == 5 and {*names} <= {*MANUAL} - {*WORKBENCH}
    customers = {case.state.customer_id for split in ("train", "dev", "heldout") for case in cases(split)}
    assert not customers & {case.state.customer_id for case in by_scenario("timed", names)}


def test_time_saved_compares_a_person_with_themselves() -> None:
    names = tuple(timed_scenarios())
    by_hand = {"kind": "manual", "person": "P5", "answers": perfect("heldout", MANUAL)}  # two minutes each
    fast = [answer | {"seconds": 30} for answer in perfect("timed", names)]
    report = summarise([by_hand, {"kind": "timed", "person": "P5", "answers": fast}])["timed"]["P5"]
    assert report["minutes"] == {"by_hand": 10, "workbench": 2.5} and report["time_saved"] == 0.75
    assert report["solved"] == report["solved_comparable"] == {"by_hand": 1, "workbench": 1}


def test_sus_runs_from_0_to_100() -> None:
    best = {f"sus{i}": "5" if i % 2 else "1" for i in range(1, 11)}
    assert sus(best) == 100
    assert sus({k: "3" for k in best}) == 50
    # Somebody whose page had no questions can answer them in a file of their own.
    asked = {"kind": "sus", "person": "P5", "answers": [], "final": best}
    assert summarise([asked])["usability"] == {"people": 1, "sus_mean": 100, "sus": {"P5": 100}}
    with pytest.raises(ValueError, match="same participant code"):
        summarise([asked, asked])


def test_one_person_can_do_two_pages() -> None:
    by_hand = {"kind": "manual", "person": "P1", "answers": perfect("heldout", MANUAL)}
    rated = [
        {"id": to_input(case).case_id, "facts": "yes" if n % 2 else "no", "policy": "yes" if n % 3 else "no"}
        for n, (case, _) in enumerate(rated_records())
    ]
    raters = [{"kind": "ratings", "person": person, "answers": rated} for person in ("P1", "P2")]
    report = summarise([by_hand, *raters])
    assert report["unfinished"] == []
    assert report["manual"]["by_person"].keys() == {"P1"}
    assert report["ratings"]["raters"] == ["P1", "P2"] and report["ratings"]["facts"]["kappa"] == 1


def test_unfinished_and_repeated_sessions_do_not_slip_in() -> None:
    session = {"kind": "manual", "person": "P1", "answers": perfect("heldout", MANUAL)}
    assert summarise([session | {"answers": []}])["unfinished"] == ["manual P1"]
    with pytest.raises(ValueError, match="same participant code"):
        summarise([session, json.loads(json.dumps(session))])


def test_raters_can_look_up_every_id_the_agent_mentions() -> None:
    """Otherwise a true statement looks invented. IDs that no bank record has are the agent's own mistake."""
    everything = world().model_dump_json()
    for item in ratings_page()["cases"] + second_ratings_page()["cases"]:
        shown = json.dumps({k: v for k, v in item.items() if k not in {"explanation", "cited"}})
        for found in re.findall(r"\b(?:[A-Z]|REF|DEV)-[A-Z0-9]+(?:-[A-Z])?\b", item["explanation"]):
            assert found in shown or found not in everything, (item["id"], found)


def test_form_times_count_for_people_who_timed_each_case_with_the_form() -> None:
    session = workbench_session("10:00")
    answers = [{"id": case_id, "seconds": 90} for case_id in from_log(session)]
    timed = from_log(session | {"person": "P2", "answers": answers})
    assert {case["minutes"] for case in timed.values()} == {1.5}
