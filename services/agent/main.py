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
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from psycopg.rows import dict_row
from pydantic import BaseModel

from services.agent import team
from services.agent.contract import AgentRun, CaseInput
from services.agent.escalation import limits
from services.agent.model import Model
from services.agent.single import investigate, prompt_version
from services.agent.team.state import budgets
from services.common.telemetry import setup_telemetry
from services.core_banking_mcp.bank import connect, scope
from services.guards import classifier_on, enabled
from services.guards.injection import classifier
from services.tools.auth import secret, sign, valid_id
from services.tools.client import Client


@asynccontextmanager
async def checkpoints() -> AsyncIterator[AsyncPostgresSaver]:
    async with await psycopg.AsyncConnection.connect(
        user="bank_agent", password=secret("AGENT_STATE_PASSWORD"), autocommit=True, row_factory=dict_row
    ) as db:
        yield AsyncPostgresSaver(db, serde=JsonPlusSerializer(allowed_msgpack_modules=[]))


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    limits()  # a limit looser than the policy must stop the service, not one case
    if enabled() and classifier_on():
        classifier()  # a guard model that scores wrongly on this machine must stop it too
    setup_telemetry(os.getenv("SERVICE_NAME", "agent"))
    if MODE == "team":
        budgets()
        async with checkpoints() as saver:
            await saver.setup()
    yield


MODE = os.getenv("AGENT_MODE", "single")
if MODE not in {"single", "team"}:
    raise ValueError("AGENT_MODE must be single or team")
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
    if MODE == "team":
        chosen = model()
        bank = team.clients(case_id, chosen, BANKING_URL)
        async with checkpoints() as saver:
            case = await asyncio.to_thread(load_case, case_id)
            if not case:
                # An info request or escalation may have changed bank status just before a crash.
                graph = team.Team(chosen, bank, 0, budgets()).graph(saver)
                saved = await graph.aget_state({"configurable": {"thread_id": case_id}})
                if not saved.next or "data" not in saved.values:
                    raise HTTPException(status.HTTP_404_NOT_FOUND)
                case = CaseInput.model_validate(saved.values["data"]["case"])
            return await team.investigate(case, bank, chosen, saver=saver)
    case = await asyncio.to_thread(load_case, case_id)
    if not case:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    chosen = model()
    client = Client(case_id, "single", url=BANKING_URL, model=chosen.name, prompt_version=prompt_version())
    # Raw on purpose: the workbench (desk.save_run) cleans it and logs what it removed.
    return await investigate(case, client, chosen)
