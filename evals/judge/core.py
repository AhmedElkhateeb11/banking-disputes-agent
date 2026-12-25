"""Ask the judge about one explanation, and save a report."""

import asyncio
import json
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from evals.run import _git
from scripts.human.build import ROOT, library
from services.agent.model import CacheMiss, Model, ModelError, config
from services.world.policy import clauses

VERSION = "judge/v1"
PROMPT = (ROOT / f"prompts/{VERSION}.md").read_text("utf-8")
OUTPUT = ROOT / "results/judge"
QUESTIONS = ("facts", "policy")
type Vote = Literal["yes", "no"]
type Row = dict[str, Any]


class Votes(BaseModel):
    facts: Vote
    policy: Vote


class Answer(Votes, extra="forbid", str_strip_whitespace=True):
    reason: str = Field(min_length=1, max_length=500)


class Item(BaseModel):
    id: str
    filed_on: str
    customer: str
    messages: list[str]
    documents: list[Row]
    transactions: list[Row]
    merchants: list[str]
    advisories: list[str]
    past_disputes: list[str]
    fraud_scores: list[str]
    decision: str
    dispute_type: str
    explanation: str
    cited: list[str]
    correct: str | None = None
    correct_rules: list[str] | None = None


# Filing window and decision clauses by dispute type.
RULES = {
    "DUP": ("2.3", "3.1", "3.2", "3.3", "3.4"),
    "AMT": ("2.3", "3.5", "3.6", "3.7", "3.8", "8.2"),
    "SUB": ("2.4", "4."),
    "NRC": ("2.5", "5."),
    "CRN": ("2.6", "6."),
    "FRD": ("2.7", "7."),
}


@cache
def procedure(kind: str) -> str:
    return next(p["text"] for p in library() if f"(`{kind}`)" in p["title"])


def messages(item: Item) -> list[Row]:
    data = item.model_dump(exclude={"explanation"}, exclude_none=True)
    data["procedure"] = procedure(item.dispute_type)
    included = {line.split()[0] for line in item.cited + (item.correct_rules or [])}
    rules = (*RULES[item.dispute_type], "1.4", "1.7", "2.1", "2.2", "2.8", "2.9", "11.")
    data["rules"] = [
        f"{key} {text}".replace("**", "")
        for key, text in clauses().items()
        if key not in included and key.removeprefix("DHP-").startswith(rules)
    ]
    case = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    explanation = json.dumps(item.explanation, ensure_ascii=False)
    content = f"<case>{case.replace('<', r'\u003c')}</case>\n"
    content += f"<explanation>{explanation.replace('<', r'\u003c')}</explanation>"
    if len(PROMPT) + len(content) >= 21000:
        raise ValueError(f"{item.id} exceeds the judge prompt budget")
    return [{"role": "system", "content": PROMPT}, {"role": "user", "content": content}]


async def judge(model: Model, item: Item) -> Row:
    request = messages(item)
    for run in (0, 1):
        try:
            reply = await model.ask(
                request, prompt_version=VERSION, run=run, schema=Answer.model_json_schema(), timeout=300
            )
            answer = Answer.model_validate_json(reply.content)
            return {"run": run, **answer.model_dump()}
        except CacheMiss:
            raise  # no saved answer and no server: that is not the judge's opinion
        except (ModelError, ValidationError):
            continue
    return {"run": 1, "facts": "invalid", "policy": "invalid", "reason": None}


async def judge_all(model: Model, items: list[Item]) -> list[Row]:
    """In order, with one request for each slot of the model server."""
    slots = asyncio.Semaphore(model.pin["parallel"])

    async def one(item: Item) -> Row:
        async with slots:
            return await judge(model, item)

    return await asyncio.gather(*(one(item) for item in items))


def save(model: Model, suffix: str, rows: list[Row], summary: Row, **metadata: Any) -> Path:
    now = datetime.now(UTC)
    report = {
        "git_sha": _git("rev-parse", "HEAD"),
        "model": model.pin["file"],
        "prompt_version": VERSION,
        "seed": config()["sampling"]["seed"],
        "created_at": now.isoformat(),
        **metadata,
        "total": len(rows),
        "invalid": sum(row["judge"]["facts"] == "invalid" for row in rows),
        "summary": summary,
        "rows": rows,
    }
    OUTPUT.mkdir(parents=True, exist_ok=True)
    path = OUTPUT / f"{now:%Y%m%dT%H%M%S%fZ}_{suffix}.json"
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(path, json.dumps({k: v for k, v in report.items() if k != "rows"}, indent=2))
    return path
