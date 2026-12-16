"""Agent service. For now it only reports whether its dependencies are reachable."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Literal

import psycopg
from fastapi import FastAPI, Response, status
from pydantic import BaseModel

from services.common.telemetry import setup_telemetry


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    setup_telemetry("agent")
    yield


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
