"""Ask the served model, and remember every answer so that a rerun needs no GPU (ADR 0002).

MODEL_URL is the model server. Without it, only remembered answers are available and a new question fails.
MODEL_CACHE_DIR is the folder of append-only answer files. The default folder is committed, so that a fresh
clone can replay them.
"""

import asyncio
import hashlib
import json
import os
import threading
import time
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any

import httpx
import yaml
from pydantic import BaseModel, ConfigDict, Field

from services.common.telemetry import logger, model_call

CONFIG = Path("config/models.yaml")
ATTEMPTS = 3
_write = threading.Lock()


class ModelError(Exception):
    """The model gave no usable answer. Never cached."""


class CacheMiss(ModelError):
    """This exact question has no remembered answer and no model server is configured."""


class ToolRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    name: str
    arguments: dict[str, Any] | None  # None when the model wrote arguments that are not a JSON object


class Reply(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str
    tool_requests: list[ToolRequest]
    finish_reason: str
    input_tokens: int
    output_tokens: int
    latency_seconds: float  # of the original call, also when replayed
    cost: float  # compute units
    replayed: bool = False
    waited: float = Field(default=0, exclude=True)  # how long the caller really waited just now


@cache
def config() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    return loaded


def gpu() -> tuple[str, float]:
    """The GPU behind MODEL_URL and its price in units per hour. An unknown name fails before any work."""
    known = config()["gpu"]
    prices = {known["name"]: known["units_per_hour"]} | known["others"]
    name = os.getenv("GPU_NAME", known["name"])
    return name, prices[name]


def spelled_out(node: Any, shared: dict[str, Any] | None = None) -> Any:
    """Write every shared definition ($ref) out where it is used."""
    if isinstance(node, list):
        return [spelled_out(item, shared) for item in node]
    if not isinstance(node, dict):
        return node
    shared = node.get("$defs", shared)
    if "$ref" in node:
        return spelled_out((shared or {})[node["$ref"].rpartition("/")[2]], shared)
    return {key: spelled_out(value, shared) for key, value in node.items() if key != "$defs"}


def parse(answer: dict[str, Any], latency: float, cost: float) -> Reply:
    try:
        choice = answer["choices"][0]
        requests = []
        for call in choice["message"].get("tool_calls") or []:
            try:
                arguments = json.loads(call["function"]["arguments"])
            except ValueError:
                arguments = None
            if not isinstance(arguments, dict):
                arguments = None
            requests.append(ToolRequest(id=call["id"], name=call["function"]["name"], arguments=arguments))
        return Reply(
            content=choice["message"].get("content") or "",
            tool_requests=requests,
            finish_reason=choice["finish_reason"],
            input_tokens=answer["usage"]["prompt_tokens"],
            output_tokens=answer["usage"]["completion_tokens"],
            latency_seconds=latency,
            cost=cost,
        )
    except (KeyError, IndexError, TypeError, AttributeError, ValueError) as error:
        raise ModelError("The model server sent an answer in an unknown shape") from error


class Model:
    def __init__(
        self,
        name: str = "qwen",
        *,
        url: str | None = None,
        cache_dir: Path | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        server_time: bool = False,
    ) -> None:
        # Evals reach the GPU through a home connection. They count the time the model server reports,
        # so a slow line does not look like a slow agent.
        self.server_time = server_time
        self.name = name
        self.pin: dict[str, Any] = config()["models"][name]
        self.engine = f"{config()['engine']['name']} {config()['engine']['version']}"
        self.url = url if url is not None else os.getenv("MODEL_URL", "")
        folder = cache_dir or Path(os.getenv("MODEL_CACHE_DIR", "results/model_answers"))
        self.file = folder / f"{name}.jsonl"
        self.transport = transport
        self.answers: dict[str, Reply] = {}
        if self.file.exists():
            for line in self.file.read_text(encoding="utf-8").splitlines():
                entry = json.loads(line)
                self.answers.setdefault(entry["question"], Reply.model_validate(entry["reply"]))

    def body(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        schema: dict[str, Any] | None,
        run: int,
    ) -> dict[str, Any]:
        sampling = config()["sampling"]
        body: dict[str, Any] = {"model": self.name, "messages": messages} | sampling
        body["seed"] = sampling["seed"] + run
        if tools:
            # Gemma's template drops a $ref, so the model would not learn what an amount looks like.
            body["tools"] = spelled_out(tools) if self.pin.get("spell_out_tools") else tools
        if schema:
            answer = {"name": "answer", "strict": True, "schema": schema}
            body["response_format"] = {"type": "json_schema", "json_schema": answer}
        # Each model family has its own switch for keeping the hidden reasoning short.
        body["chat_template_kwargs"] = (
            {"reasoning_effort": self.pin["reasoning"]}
            if self.name == "gpt-oss"
            else {"enable_thinking": False}
        )
        return body

    def key(self, body: dict[str, Any], prompt_version: str, run: int) -> str:
        identity = [self.pin["sha256"], self.pin["quantization"], self.engine, prompt_version, run, body]
        return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()

    async def ask(
        self,
        messages: list[dict[str, Any]],
        *,
        prompt_version: str,
        run: int = 0,
        tools: list[dict[str, Any]] | None = None,
        schema: dict[str, Any] | None = None,
        timeout: float = 60,
        context_budget: int | None = None,
    ) -> Reply:
        body = self.body(messages, tools, schema, run)
        key = self.key(body, prompt_version, run)
        known = self.answers.get(key)
        with model_call(
            self.name,
            version=f"{self.pin['file']} on {self.engine}",
            prompt_version=prompt_version,
            context_used=known.input_tokens if known else 0,
            original_latency_seconds=known.latency_seconds if known else None,
        ) as usage:
            if context_budget is not None:
                usage.span.set_attribute("context.budget_tokens", context_budget)
            reply = known.model_copy(update={"replayed": True}) if known else await self.live(body, timeout)
            usage.input_tokens, usage.output_tokens = reply.input_tokens, reply.output_tokens
            usage.cost = reply.cost
            usage.span.set_attribute("context.used_tokens", reply.input_tokens)
        if not known:
            self.remember(key, prompt_version, run, reply)
        return reply

    async def live(self, body: dict[str, Any], timeout: float) -> Reply:
        if not self.url:
            raise CacheMiss("No remembered answer for this question, and MODEL_URL is not set")
        problem = "is unreachable"
        started = time.perf_counter()  # failed attempts count too: the case waited for them
        for attempt in range(1, ATTEMPTS + 1):
            try:
                async with httpx.AsyncClient(
                    base_url=self.url, timeout=timeout, trust_env=False, transport=self.transport
                ) as client:
                    response = await client.post("/v1/chat/completions", json=body)
                if response.status_code < 500:
                    response.raise_for_status()
                    answer = response.json()
                    waited = latency = time.perf_counter() - started
                    if self.server_time and (own := answer.get("timings")):
                        latency = (own["prompt_ms"] + own["predicted_ms"]) / 1000
                    cost = latency / 3600 * gpu()[1]
                    return parse(answer, latency, cost).model_copy(update={"waited": waited})
            except httpx.TransportError as error:
                timed_out = isinstance(error, httpx.ReadTimeout)
                problem = "did not answer in time" if timed_out else "is unreachable"
            except (httpx.HTTPStatusError, ValueError) as error:
                raise ModelError("The model server refused the request") from error
            if attempt < ATTEMPTS:
                await asyncio.sleep(0.5 * 2 ** (attempt - 1))
        raise ModelError(f"The model server {problem}")

    def remember(self, key: str, prompt_version: str, run: int, reply: Reply) -> None:
        entry = {
            "question": key,  # not named "key": the secret scanner would take the hash for one
            "model": self.pin["file"],
            "engine": self.engine,
            "prompt_version": prompt_version,
            "run": run,
            "gpu": gpu()[0],
            "asked_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "reply": reply.model_dump(mode="json"),
        }
        with _write:
            self.answers.setdefault(key, reply)
            try:
                self.file.parent.mkdir(parents=True, exist_ok=True)
                with self.file.open("a", encoding="utf-8", newline="\n") as file:
                    file.write(json.dumps(entry) + "\n")
            except OSError:  # the agent container may not write here; the case itself can go on
                logger.warning("A model answer could not be saved")
