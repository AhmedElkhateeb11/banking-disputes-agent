"""Single-worker, process-local demo faults. The admin route is never an MCP tool."""

import asyncio
import hmac
import os
import time
from collections.abc import Collection
from typing import Literal

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from pydantic import Field

from services.tools.schema import Code, Identifier, Strict, failure


class Fault(Strict):
    tool: Identifier = "all"
    mode: Literal["clear", "timeout", "slow", "error_500", "malformed_json", "wrong_schema", "empty"]
    only: str | None = Field(default=None, max_length=80)  # break calls about this one ID; banking only
    count: int | None = Field(default=None, gt=0)
    duration: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    delay: float = Field(default=0.5, gt=0, le=20)  # seconds that a slow call waits before its normal answer


def reject(code: Code, status: int) -> Response:
    return JSONResponse(failure(code).model_dump(mode="json"), status_code=status)


class Faults:
    def __init__(self, app: FastAPI) -> None:
        self.active: dict[str, tuple[Fault, float]] = {}
        app.add_api_route("/admin/fault", self.configure, methods=["POST"])

    async def configure(self, request: Request) -> Response:
        key = os.getenv("FAULT_ADMIN_KEY", "")
        supplied = request.headers.get("x-admin-key", "")
        if os.getenv("FAULTS_ENABLED") != "1" or not key:
            return reject(Code.MISSING, 404)
        if not hmac.compare_digest(key.encode(), supplied.encode()):
            return reject(Code.DENIED, 403)
        try:
            fault = Fault.model_validate_json(await request.body())
        except ValueError:
            return reject(Code.INVALID, 400)
        if fault.mode == "clear":
            if fault.tool == "all":
                self.active.clear()
            else:
                self.active.pop(fault.tool, None)
        else:
            self.active[fault.tool] = (fault, time.monotonic() + (fault.duration or float("inf")))
        return Response(status_code=204)

    async def intercept(self, tool: str, about: Collection[object] = ()) -> Response | None:
        for target in (tool, "all"):
            if target not in self.active:
                continue
            fault, end = self.active[target]
            if time.monotonic() >= end:
                del self.active[target]
                continue
            if fault.only and fault.only not in about:
                continue
            if fault.count is not None:
                fault.count -= 1
                if not fault.count:
                    del self.active[target]
            match fault.mode:
                case "timeout":
                    await asyncio.sleep(20)
                    return reject(Code.TIMEOUT, 504)
                case "slow":
                    await asyncio.sleep(fault.delay)
                    return None
                case "error_500":
                    return reject(Code.UNAVAILABLE, 500)
                case "malformed_json":
                    return Response("{", media_type="application/json")
                case "wrong_schema":
                    return JSONResponse({"unexpected": True})
                case "empty":
                    return Response(status_code=200)
        return None
