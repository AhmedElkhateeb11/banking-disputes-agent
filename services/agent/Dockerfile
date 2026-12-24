# syntax=docker/dockerfile:1
FROM ghcr.io/astral-sh/uv:python3.12-trixie-slim AS builder
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_NO_DEV=1 UV_PYTHON_DOWNLOADS=0
COPY pyproject.toml uv.lock .python-version ./
# The analysts' screen adds "--group ui". The other services stay without it.
ARG EXTRA=""
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked $EXTRA
# The input guard's classifier, checked against pinned hashes (ADR 0009). The cache keeps rebuilds offline.
COPY scripts/fetch_guard_model.py ./scripts/
RUN --mount=type=cache,target=/root/.cache/guard .venv/bin/python scripts/fetch_guard_model.py \
    /root/.cache/guard/wolf-defender-edge-v2.2 && cp -r /root/.cache/guard/wolf-defender-edge-v2.2 /app/guard-model
COPY services ./services
COPY scripts/telemetry_smoke.py ./scripts/
# The policy search model (pinned and checked by its sha256), so no service downloads at run time.
RUN .venv/bin/python -m services.retrieval.embedding

FROM python:3.12-slim-trixie
RUN groupadd --system --gid 999 nonroot && useradd --system --gid 999 --uid 999 --no-create-home nonroot
COPY --from=builder --chown=root:root /app /app
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 GUARD_MODEL_DIR=/app/guard-model
USER nonroot
WORKDIR /app
CMD ["uvicorn", "services.agent.main:app", "--host", "0.0.0.0", "--port", "8000"]
