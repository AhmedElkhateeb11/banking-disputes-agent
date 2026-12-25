"""Judge every nonempty proposal rationale from an evaluation run."""

import argparse
import asyncio
import json
from pathlib import Path

from evals.judge.core import QUESTIONS, Item, Row, judge_all, save
from scripts.human import build
from services.agent.model import Model


async def score(model: Model, results: Path) -> Path:
    data = json.loads(results.read_text("utf-8"))
    cases = {case.id: case for split in data["splits"] for case in build.cases(split)}
    found: list[tuple[int, Item]] = []
    for index, record in enumerate(data["records"]):
        proposal = record["run"].get("proposal")
        if not proposal or not (proposal.get("rationale") or "").strip():
            continue
        case_id = record["score"]["case_id"]
        # With the right answer beside it, as in round two: the judge is only validated for that.
        case = cases[case_id]
        found.append((index, Item.model_validate(build.rated_item(case, record) | build.correct(case))))
    votes = await judge_all(model, [item for _, item in found])
    rows: list[Row] = [
        {"record": index, "id": data["records"][index]["score"]["case_id"], "judge": vote}
        for (index, _), vote in zip(found, votes, strict=True)
    ]
    valid = [r["judge"] for r in rows if r["judge"]["facts"] != "invalid"]
    summary: Row = {"valid": len(valid)}
    for q in QUESTIONS:
        summary[f"{q}_share"] = sum(a[q] == "yes" for a in valid) / len(valid) if valid else None
    return save(model, "score", rows, summary, results=str(results))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", required=True, type=Path)
    asyncio.run(score(Model("gpt-oss"), parser.parse_args().results))
