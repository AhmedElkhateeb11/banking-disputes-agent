"""Stateless Streamable HTTP. Identity belongs to the individual HTTP request."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import psycopg
from fastapi import FastAPI, Request, Response
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.types import Receive, Scope, Send

from services.core_banking_mcp.bank import action, record_fault
from services.core_banking_mcp.reads import read
from services.tools.auth import Identity
from services.tools.faults import Faults, reject
from services.tools.schema import DESCRIPTIONS, INPUTS, READS, ROLES, WRITES, Code, Failure, Result, failure

server = Server("niletrust")
manager = StreamableHTTPSessionManager(server, stateless=True, json_response=True)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    async with manager.run():
        yield


app = FastAPI(lifespan=lifespan)
faults = Faults(app)


@app.middleware("http")
async def authenticate(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    if request.url.path.startswith("/mcp"):
        try:
            identity = Identity.verify(request.headers)
        except (KeyError, RuntimeError):
            return reject(Code.DENIED, 403)
        if not identity:
            return reject(Code.DENIED, 403)
        request.state.identity = identity
        if request.method == "POST":
            try:
                body = await request.json()
                if body.get("method") == "tools/call":
                    tool = body["params"]["name"]
                    if not isinstance(tool, str) or tool not in INPUTS:
                        return reject(Code.INVALID, 400)
                    about = list((body["params"].get("arguments") or {}).values())
                    if fault := await faults.intercept(tool, about):
                        if tool in WRITES:
                            try:
                                await asyncio.to_thread(record_fault, identity, tool)
                            except psycopg.Error:
                                return reject(Code.UNAVAILABLE, 503)
                        return fault
            except (ValueError, KeyError, AttributeError, TypeError):
                return reject(Code.INVALID, 400)
    return await call_next(request)


class Transport:
    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await manager.handle_request(scope, receive, send)


app.mount("/mcp", Transport())


def current() -> Identity:
    request = server.request_context.request
    if request is None:
        raise RuntimeError("HTTP required")
    identity: Identity = request.state.identity
    return identity


async def discover() -> list[types.Tool]:
    return [
        types.Tool(name=name, description=DESCRIPTIONS[name], inputSchema=INPUTS[name].model_json_schema())
        for name in sorted(ROLES[current().role])
    ]


async def invoke(name: str, arguments: dict[str, Any]) -> types.CallToolResult:
    result: Result
    try:
        if name in WRITES:
            result = await asyncio.to_thread(action, current(), name, arguments)
        elif name in READS:
            result = await asyncio.to_thread(read, current(), name, arguments)
        else:
            result = failure(Code.INVALID)
    except psycopg.Error:
        result = failure(Code.UNAVAILABLE)
    except Exception:
        result = failure(Code.MALFORMED)
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=result.model_dump_json())],
        structuredContent=result.model_dump(mode="json"),
        isError=isinstance(result, Failure),
    )


# Pydantic validation runs inside the handler so refused writes are audited too.
server.list_tools()(discover)  # type: ignore[no-untyped-call]
server.call_tool(validate_input=False)(invoke)
