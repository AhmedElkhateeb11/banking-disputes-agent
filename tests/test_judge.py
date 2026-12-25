import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from evals.judge import core, validate
from evals.judge.score import score
from scripts.human import build
from services.agent.model import CacheMiss, Model, ModelError

GOOD = SimpleNamespace(content='{"facts":"yes","policy":"no","reason":"Wrong rule."}')


def fake() -> Mock:
    model = Mock(spec=Model)
    model.pin = {"file": "fake", "parallel": 1}
    model.ask = AsyncMock(return_value=GOOD)
    return model


def test_agreement() -> None:
    rows = [
        {"judge": {"facts": j}, "P1": {"facts": a}, "P5": {"facts": b}}
        for j, a, b in [
            ("yes", "yes", "yes"),
            ("yes", "yes", "no"),
            ("yes", "no", "no"),
            ("no", "no", "no"),
        ]
    ]
    result = validate.metrics(rows, ("P1", "P5"), "facts")
    assert result["counts"]["P1"] == {"yes": 2, "no": 2}
    assert result["judge_vs_P1"] == {"n": 4, "agreement": 0.75, "kappa": 0.5}
    assert result["judge_vs_P5"]["kappa"] == 0.2
    assert result["P1_vs_P5"]["kappa"] == 0.5
    assert result["judge_vs_consensus"] == {"n": 3, "agreement": 2 / 3, "kappa": 0.4}
    rows[0]["judge"]["facts"] = "invalid"
    result = validate.metrics(rows, ("P1", "P5"), "facts")
    assert result["judge_vs_consensus"]["n"] == 2
    assert result["P1_vs_P5"]["n"] == 4
    assert validate.compare([], []) == {"n": 0, "agreement": None, "kappa": None}


def test_retry() -> None:
    model = fake()
    item = validate.page_items(1)[0]
    model.ask.side_effect = [ModelError(), GOOD]
    assert asyncio.run(core.judge(model, item))["facts"] == "yes"
    assert [c.kwargs["run"] for c in model.ask.await_args_list] == [0, 1]
    model.ask.side_effect = [SimpleNamespace(content=""), SimpleNamespace(content='{"facts":"yes"}')]
    assert asyncio.run(core.judge(model, item)) == {
        "run": 1,
        "facts": "invalid",
        "policy": "invalid",
        "reason": None,
    }
    model.ask.side_effect = CacheMiss()
    with pytest.raises(CacheMiss):  # without a model there is no result, not forty invalid ones
        asyncio.run(core.judge(model, item))


@pytest.mark.parametrize("number", [1, 2])
def test_page_budget(number: int) -> None:
    items = validate.page_items(number)
    assert len(items) == 40
    for item in items:
        request = core.messages(item)
        assert sum(len(m["content"]) for m in request) / 3.5 < 6000
        assert ('"correct_rules":' in request[1]["content"]) == (number == 2)
        assert f"SOP-{item.dispute_type}" in request[1]["content"]


@pytest.mark.parametrize("number", [1, 2])
def test_labels_never_reach_model(number: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(core, "OUTPUT", tmp_path)
    monkeypatch.setattr(validate, "FOLDER", tmp_path)
    split, _, kind, people = validate.ROUNDS[number]
    items = validate.page_items(number)
    requests = []
    for vote in ("yes", "no"):
        for person in people:
            answers = [
                {"id": i.id, "facts": vote, "policy": vote, "note": f"private {vote}"}
                for i in reversed(items)
            ]
            data = {"kind": kind, "person": person, "answers": answers}
            (tmp_path / f"{kind}_{person}.json").write_text(json.dumps(data), "utf-8")
        model = fake()
        path = asyncio.run(validate.validate(model, number))
        report = json.loads(path.read_text("utf-8"))
        assert report["total"] == model.ask.await_count == 40
        assert report["round"] == number and report["split"] == split
        assert report["rows"][0]["P5"] == {"facts": vote, "policy": vote}
        assert ("P1" in report["rows"][0]) == (number == 2)
        requests.append(model.ask.await_args_list)
    assert requests[0] == requests[1]


def test_score(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(core, "OUTPUT", tmp_path)
    case, record = build.rated_records()[0]
    source = tmp_path / "eval.json"
    records = [record, {"run": {"proposal": None}}, {"run": {"proposal": {"rationale": " "}}}, record]
    source.write_text(json.dumps({"splits": ["dev"], "records": records}), "utf-8")
    model = fake()
    model.ask.side_effect = [GOOD, ModelError(), ModelError()]
    report = json.loads(asyncio.run(score(model, source)).read_text("utf-8"))
    assert report["invalid"] == 1 and report["total"] == 2
    assert report["summary"] == {"valid": 1, "facts_share": 1, "policy_share": 0}
    content = model.ask.await_args_list[0].args[0][1]["content"]
    assert '"correct":' in content and '"correct_rules":' in content  # as in round two
    assert case.id not in content
    assert build.rated_item(case, record)["id"] in content
