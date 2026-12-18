"""Agent service: investigates a case that trusted intake has opened, and reports its own health."""

import asyncio
import hmac
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import cache
from typing import Annotated, Literal

import psycopg
from fastapi import FastAPI, Header, HTTPException, Response, status
from pydantic import BaseModel

from services.agent.contract import AgentRun, CaseInput
from services.agent.escalation import limits
from services.agent.model import Model
from services.agent.single import PROMPT, investigate
from services.common.telemetry import setup_telemetry
from services.core_banking_mcp.bank import connect, scope
from services.tools.auth import sign, valid_id
from services.tools.client import Client


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    limits()  # a limit looser than the policy must stop the service, not one case
    setup_telemetry("agent")
    yield


BANKING_URL = os.getenv("BANKING_URL", "http://banking:8000/mcp/")
app = FastAPI(lifespan=lifespan, title="NileTrust dispute agent")


class Health(BaseModel):
    status: Literal["ok", "degraded"]
    database: bool
    pgvector: bool


def check_database() -> tuple[bool, bool]:
    """Return (database reachable, pgvector installed). Connection settings come from PG* variables."""
    try:
        with psycopg.connect(connect_timeout=2) as conn:
            row = conn.execute("SELECT 1 FROM pg_extension WHERE extname = 'vector'").fetchone()
    except psycopg.Error:
        return False, False
    return True, row is not None


@app.get("/healthz")
def healthz(response: Response) -> Health:
    database, pgvector = check_database()
    healthy = database and pgvector
    if not healthy:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return Health(status="ok" if healthy else "degraded", database=database, pgvector=pgvector)


@cache
def model() -> Model:
    return Model(os.getenv("MODEL_NAME", "qwen"))


def load_case(case_id: str) -> CaseInput | None:
    """Read the case with the agent's own read-only login, which sees this one case and nothing else."""
    with connect("reader") as db:
        scope(db, case_id)
        row = db.execute(
            """SELECT case_id,customer_id,account_id,disputed_txn_ids,filed_on,conversation
            FROM cases WHERE case_id=%s AND status='open'""",
            (case_id,),
        ).fetchone()
    return CaseInput.model_validate(row) if row else None


@app.post("/cases/{case_id}/investigate")
async def start(case_id: str, x_signature: Annotated[str, Header()] = "") -> AgentRun:
    """Only trusted code that holds the bank's key can start the agent."""
    expected = sign("investigate:" + case_id) if valid_id(case_id) else ""
    if not expected or not hmac.compare_digest(expected.encode(), x_signature.encode()):
        raise HTTPException(status.HTTP_403_FORBIDDEN)
    case = await asyncio.to_thread(load_case, case_id)
    if not case:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    chosen = model()
    client = Client(case_id, "single", url=BANKING_URL, model=chosen.name, prompt_version=PROMPT)
    return await investigate(case, client, chosen)
