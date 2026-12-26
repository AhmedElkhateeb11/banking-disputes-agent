import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from services.agent.model import CacheMiss, Model, ModelError, Reply
from services.agent.single import WORK_OUT, tool_schemas

QUESTION = [{"role": "user", "content": "Is T-1 a duplicate?"}]


def answer(arguments: str = '{"txn_id": "T-1"}') -> dict[str, Any]:
    call = {"id": "1", "type": "function", "function": {"name": "get_transaction", "arguments": arguments}}
    return {
        "choices": [{"finish_reason": "tool_calls", "message": {"content": None, "tool_calls": [call]}}],
        "usage": {"prompt_tokens": 12, "completion_tokens": 5},
    }


class Server:
    """Counts the requests that reach the model server."""

    def __init__(self, *responses: httpx.Response | Exception) -> None:
        self.responses = list(responses)
        self.bodies: list[dict[str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.bodies.append(json.loads(request.content))
        response = self.responses.pop(0) if self.responses else httpx.Response(200, json=answer())
        if isinstance(response, Exception):
            raise response
        return response


def live(folder: Path, server: Server, name: str = "qwen") -> Model:
    return Model(name, url="http://model", cache_dir=folder, transport=httpx.MockTransport(server))


def ask(model: Model, messages: list[dict[str, Any]] = QUESTION, **options: Any) -> Reply:
    settings: dict[str, Any] = {"prompt_version": "single-v1"} | options
    return asyncio.run(model.ask(messages, **settings))


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    async def skip(_: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", skip)


def test_a_rerun_needs_no_server(tmp_path: Path) -> None:
    server = Server()
    first = ask(live(tmp_path, server))
    again = ask(Model(url="", cache_dir=tmp_path))
    assert len(server.bodies) == 1
    assert not first.replayed and again.replayed
    assert again == first.model_copy(update={"replayed": True, "waited": 0})
    assert again.tool_requests[0].arguments == {"txn_id": "T-1"}


def test_every_run_is_its_own_sample(tmp_path: Path) -> None:
    server = Server()
    model = live(tmp_path, server)
    for run in range(5):
        ask(model, run=run)
    assert len({body["seed"] for body in server.bodies}) == 5


@pytest.mark.parametrize(
    "change",
    [
        {"messages": [{"role": "user", "content": "Is T-2 a duplicate?"}]},
        {"prompt_version": "single-v2"},
        {"tools": [{"type": "function", "function": {"name": "other", "parameters": {}}}]},
        {"schema": {"type": "object"}},
    ],
)
def test_a_changed_question_is_not_replayed(tmp_path: Path, change: dict[str, Any]) -> None:
    ask(live(tmp_path, Server()))
    with pytest.raises(CacheMiss):
        ask(Model(url="", cache_dir=tmp_path), **change)


def test_models_do_not_share_answers(tmp_path: Path) -> None:
    ask(live(tmp_path, Server()))
    (tmp_path / "qwen.jsonl").rename(tmp_path / "gemma.jsonl")
    with pytest.raises(CacheMiss):
        ask(Model("gemma", url="", cache_dir=tmp_path))


def test_gemma_gets_tools_without_references() -> None:
    schemas = tool_schemas()
    assert "$ref" in json.dumps(schemas)
    gemma = Model("gemma", url="").body([], schemas, None, 0)["tools"]
    assert "$ref" not in json.dumps(gemma) and "$defs" not in json.dumps(gemma)
    add = next(t for t in gemma if t["function"]["name"] == WORK_OUT)["function"]["parameters"]["properties"][
        "add"
    ]
    assert add["items"]["type"] == "string"
    assert (
        Model("qwen", url="").body([], schemas, None, 0)["tools"] == schemas
    )  # its saved answers still count


def test_brief_outage_is_retried_and_failures_are_not_remembered(tmp_path: Path) -> None:
    flaky = Server(httpx.ConnectError("down"), httpx.Response(503))
    assert ask(live(tmp_path / "a", flaky)).input_tokens == 12
    assert len(flaky.bodies) == 3

    for server in (
        Server(*[httpx.Response(500)] * 3),
        Server(httpx.Response(400)),
        Server(httpx.Response(200, json={})),
    ):
        with pytest.raises(ModelError):
            ask(live(tmp_path / "b", server))
    assert not (tmp_path / "b").exists()


@pytest.mark.parametrize(
    ("failure", "message"),
    [(httpx.ReadTimeout("slow"), "did not answer in time"), (httpx.ConnectError("down"), "is unreachable")],
)
def test_a_slow_model_is_not_reported_as_unreachable(
    tmp_path: Path, failure: httpx.TransportError, message: str
) -> None:
    with pytest.raises(ModelError, match=message):
        ask(live(tmp_path, Server(*[failure] * 3)))


@pytest.mark.parametrize("arguments", ["{broken", "[1]", '"text"'])
def test_broken_tool_arguments_are_reported_not_raised(tmp_path: Path, arguments: str) -> None:
    server = Server(httpx.Response(200, json=answer(arguments)))
    assert ask(live(tmp_path, server)).tool_requests[0].arguments is None


def test_evals_count_the_servers_time_and_not_the_connection(tmp_path: Path) -> None:
    timed = answer() | {"timings": {"prompt_ms": 400, "predicted_ms": 2600}}
    server = httpx.MockTransport(Server(httpx.Response(200, json=timed)))
    model = Model(url="http://model", cache_dir=tmp_path, transport=server, server_time=True)
    first = ask(model)
    assert first.latency_seconds == 3 and first.waited < 3
    assert ask(Model(url="", cache_dir=tmp_path)).latency_seconds == 3


def test_an_answer_names_the_gpu_that_gave_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    timed = answer() | {"timings": {"prompt_ms": 0, "predicted_ms": 3_600_000}}
    monkeypatch.setenv("GPU_NAME", "T4")
    transport = httpx.MockTransport(Server(httpx.Response(200, json=timed)))
    model = Model("qwen", url="http://model", cache_dir=tmp_path, transport=transport, server_time=True)
    assert ask(model).cost == pytest.approx(1.32)
    assert json.loads((tmp_path / "qwen.jsonl").read_text("utf-8"))["gpu"] == "T4"
    monkeypatch.setenv("GPU_NAME", "H100")
    with pytest.raises(KeyError):
        ask(live(tmp_path, Server()), run=1)
