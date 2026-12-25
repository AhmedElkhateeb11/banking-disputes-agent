"""Compare the judge with development (1) or test (2) ratings."""

import argparse
import asyncio
import json
from pathlib import Path

from evals.judge.core import QUESTIONS, Item, Row, Votes, judge_all, save
from scripts.human import build
from scripts.human.score import FOLDER, kappa
from services.agent.model import Model

ROUNDS = {
    1: ("development", "3_rate_explanations.html", "ratings", ("P5",)),
    2: ("test", "4_rate_explanations_again.html", "ratings2", build.SECOND_RATERS),
}


def page_items(number: int) -> list[Item]:
    _, filename, kind, _ = ROUNDS[number]
    html = (build.OUT / filename).read_text("utf-8")
    page = json.loads(html.split('id="data">', 1)[1].split("</script>", 1)[0])
    items = [Item.model_validate(case) for case in page["cases"]]
    if page["kind"] != kind or len({i.id for i in items}) != len(items) or len(items) != build.RATED:
        raise ValueError(f"Unexpected page for round {number}")
    return items


def ratings(kind: str, person: str, ids: set[str]) -> dict[str, Row]:
    data = json.loads((FOLDER / f"{kind}_{person}.json").read_text("utf-8"))
    answers = {a["id"]: Votes.model_validate(a).model_dump() for a in data["answers"]}
    if (
        (data["kind"], data["person"]) != (kind, person)
        or answers.keys() != ids
        or len(data["answers"]) != len(ids)
    ):
        raise ValueError(f"Mismatched ratings for {kind} {person}")
    return answers


def compare(first: list[str], second: list[str]) -> Row:
    n = len(first)
    matches = sum(a == b for a, b in zip(first, second, strict=True))
    return {"n": n, "agreement": matches / n if n else None, "kappa": kappa(first, second) if n else None}


def metrics(rows: list[Row], people: tuple[str, ...], question: str) -> Row:
    votes = {p: [r[p][question] for r in rows] for p in ("judge", *people)}
    result: Row = {"counts": {p: {"yes": v.count("yes"), "no": v.count("no")} for p, v in votes.items()}}
    valid = [r for r in rows if r["judge"][question] != "invalid"]
    for person in people:
        result[f"judge_vs_{person}"] = compare(
            [r["judge"][question] for r in valid], [r[person][question] for r in valid]
        )
    if len(people) == 2:
        a, b = people
        result[f"{a}_vs_{b}"] = compare(votes[a], votes[b])
        agreed = [r for r in rows if r[a][question] == r[b][question]]
        result["agreed_items"] = len(agreed)
        both = [r for r in valid if r[a][question] == r[b][question]]
        result["judge_vs_consensus"] = compare(
            [r["judge"][question] for r in both], [r[a][question] for r in both]
        )
    return result


async def validate(model: Model, number: int) -> Path:
    split, _, kind, people = ROUNDS[number]
    items = page_items(number)
    ids = {i.id for i in items}
    labels = {p: ratings(kind, p, ids) for p in people}
    votes = await judge_all(model, items)
    rows = [
        {"id": i.id, "judge": vote, **{p: labels[p][i.id] for p in people}}
        for i, vote in zip(items, votes, strict=True)
    ]
    summary = {q: metrics(rows, people, q) for q in QUESTIONS}
    return save(model, f"round{number}", rows, summary, round=number, split=split)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--round", required=True, type=int, choices=ROUNDS)
    asyncio.run(validate(Model("gpt-oss"), parser.parse_args().round))
