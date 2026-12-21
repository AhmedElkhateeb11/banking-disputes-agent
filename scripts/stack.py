"""Read back what the monitoring stack stored. Runs inside the compose network (the `ops` service)."""

import time
from typing import Any

import httpx

TEMPO, LOKI, PROMETHEUS = "http://tempo:3200", "http://loki:3100", "http://prometheus:9090"
MOST = 5000  # results per question


def get(url: str, **params: str | int) -> Any:
    response = httpx.get(
        url, params=params, headers={"Accept": "application/json"}, timeout=30, trust_env=False
    )
    response.raise_for_status()
    return response.json()


def window(minutes: int) -> dict[str, int]:
    now = int(time.time())
    return {"start": now - minutes * 60, "end": now + 1}


def find_traces(query: str, minutes: int) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = get(f"{TEMPO}/api/search", q=query, limit=MOST, **window(minutes)).get(
        "traces", []
    )
    if len(found) >= MOST:
        raise RuntimeError(f"More than {MOST} traces match. Choose fewer minutes.")
    return found


def trace(trace_id: str, minutes: int) -> Any:
    """With a time window Tempo opens only the blocks of that time."""
    return get(f"{TEMPO}/api/traces/{trace_id}", **window(minutes))
