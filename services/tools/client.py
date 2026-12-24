"""Typed client for the server's stateless JSON response mode."""

import asyncio
import hashlib
import json
import secrets
from typing import Any, cast
from uuid import uuid4

import httpx
from mcp.types import CallToolResult, JSONRPCResponse, ListToolsResult

from services.agent.contract import ToolCall
from services.common.telemetry import guard_block, report_tool_error, tool_call
from services.tools.auth import Identity
from services.tools.schema import (
    ALWAYS_GATED,
    INPUTS,
    READS,
    WRITES,
    Applied,
    Code,
    Failure,
    Pending,
    Result,
    Role,
    failure,
)

TIMEOUTS = {name: (6.0 if name in {"parse_evidence", "get_fraud_score"} else 4.0) for name in INPUTS}


def decode(tool: str, payload: dict[str, Any]) -> Result:
    reply = CallToolResult.model_validate(payload, strict=True)
    data = reply.structuredContent
    if not data:
        return failure(Code.MALFORMED)
    raw = json.dumps(data, allow_nan=False)
    if reply.isError:
        error = Failure.model_validate_json(raw)
        # Never relay messages or let a remote payload turn a refusal into a retry.
        if error.retryable != failure(error.error_code).retryable:
            return failure(Code.MALFORMED)
        return failure(error.error_code)
    if tool in READS:
        return cast(Result, READS[tool][1].model_validate_json(raw, strict=True))
    if data.get("status") == "pending_approval" and tool in WRITES.keys() - {"escalate_to_analyst"}:
        return Pending.model_validate(data)
    if data.get("status") == "ok":
        applied = Applied.model_validate(data)
        if tool in ALWAYS_GATED and not applied.approval_id:
            return failure(Code.MALFORMED)
        if (tool == "request_customer_info") != bool(applied.question):
            return failure(Code.MALFORMED)
        return applied
    return failure(Code.MALFORMED)


class Client:
    def __init__(
        self,
        case_id: str,
        role: Role,
        *,
        url: str = "http://banking:8000/mcp/",
        model: str = "unknown",
        prompt_version: str = "unknown",
        retries: int = 2,
        stable_writes: bool = False,
    ) -> None:
        self.case_id = case_id
        self.role = role
        self.stable_writes = stable_writes
        self.url = url
        self.model = model
        self.prompt = prompt_version
        self.retries = max(0, retries)

    async def rpc(
        self, ctx: Identity, method: str, params: dict[str, Any], timeout: float
    ) -> dict[str, Any] | Failure:
        request_id = str(uuid4())
        try:
            headers = ctx.headers() | {"accept": "application/json, text/event-stream"}
        except (KeyError, RuntimeError):
            return failure(Code.DENIED)
        try:
            async with (
                asyncio.timeout(timeout),
                httpx.AsyncClient(trust_env=False, timeout=timeout) as client,
            ):
                response = await client.post(
                    self.url,
                    headers=headers,
                    json={"jsonrpc": "2.0", "id": request_id, "method": method, "params": params},
                )
            if response.status_code >= 500:
                return failure(Code.UNAVAILABLE)
            if response.status_code in {401, 403}:
                return failure(Code.DENIED)
            if response.status_code != 200:
                return failure(Code.INVALID)
            reply = JSONRPCResponse.model_validate_json(response.content, strict=True)
            if reply.id != request_id:
                return failure(Code.MALFORMED)
            return reply.result
        except (TimeoutError, httpx.TimeoutException):
            return failure(Code.TIMEOUT)
        except httpx.TransportError:
            return failure(Code.UNAVAILABLE)
        except (ValueError, TypeError, httpx.HTTPError, RecursionError):
            return failure(Code.MALFORMED)

    async def list_tools(self) -> list[str] | Failure:
        data = await self.rpc(Identity(self.case_id, self.role), "tools/list", {}, 4)
        if isinstance(data, Failure):
            return data
        try:
            return [t.name for t in ListToolsResult.model_validate(data, strict=True).tools]
        except ValueError:
            return failure(Code.MALFORMED)

    async def call(
        self, tool: str, params: dict[str, Any], *, idempotency_key: str | None = None, approval: str = ""
    ) -> tuple[ToolCall, Result]:
        if self.stable_writes and tool in WRITES and idempotency_key is None:
            identity = json.dumps([self.case_id, tool, params], sort_keys=True)
            idempotency_key = hashlib.sha256(identity.encode()).hexdigest()
        key = (idempotency_key or str(uuid4())) if tool in WRITES else ""
        ctx = Identity(self.case_id, self.role, key, approval, self.prompt, self.model)
        result: Result = failure(Code.INVALID)
        attempts = 1
        with tool_call(tool if tool in INPUTS else "unknown") as span:
            if tool in INPUTS:
                for attempts in range(1, self.retries + 2):
                    data = await self.rpc(
                        ctx, "tools/call", {"name": tool, "arguments": params}, TIMEOUTS[tool]
                    )
                    try:
                        result = data if isinstance(data, Failure) else decode(tool, data)
                    except (ValueError, TypeError, RecursionError):
                        result = failure(Code.MALFORMED)
                    if not isinstance(result, Failure) or not result.retryable or attempts > self.retries:
                        break
                    await asyncio.sleep(0.1 * 2 ** (attempts - 1) + secrets.randbelow(100) / 1000)
            span.set_attribute("tool.attempts", attempts)
            record = ToolCall(tool=tool, params=params, attempts=attempts)
            if isinstance(result, Failure):
                if result.error_code == Code.GUARD:  # the agent's own text was refused, not a broken tool
                    guard_block("output")
                else:
                    report_tool_error(result.error_code.value)
                record.status = "error"
                record.error_code = result.error_code.value
            elif isinstance(result, Pending):
                record.status = "pending_approval"
                record.approval_id = result.proposal_id
            elif isinstance(result, Applied):
                record.approval_id = result.approval_id
            return record, result
