# NileTrust dispute agent

An agentic workbench that helps a fictional bank's analysts investigate disputed card transactions. All data is synthetic.

**Status:** early build. The stack starts and reports its health; the agent itself is not built yet.

## Run it
Needs Docker.
```
docker compose up --build --wait
curl http://127.0.0.1:8080/healthz
```
No configuration is required. To set your own database password before the first start, copy `.env.example` to `.env`.

## Check it
Needs [uv](https://docs.astral.sh/uv/).
```
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest -q
uv run python -m scripts.check_leaks
```

## Regenerate the data
The mock bank (`data/world/`) and the eval cases (`evals/cases/`) come from one seed. A test fails if the committed files differ from what the generator produces.
```
uv run python -m scripts.generate_world --seed 42
uv run python -m scripts.generate_disputes --seed 42
```
To add a situation, add a function to `scripts/worldgen/scenarios.py` and regenerate.

## Evaluate an agent
```
uv run python -m evals.run --split dev --agent always-escalate
uv run python -m evals.run --case path/to/new_case.json --agent package.module:function
```
`make eval CASE=...` does the same. Each run writes a file to `results/eval/` with the git SHA, model, prompt version, seed and every tool call. Use `--split heldout` only for numbers that will be reported. `evals/score.py` defines each metric.

Project rules are in `AGENTS.md` and the full specification is in `CLAUDE.md`.

## Monitoring

After `docker compose up --build --wait`, run `docker compose run --rm telemetry-smoke`.
It checks a synthetic case in Tempo, Loki and Prometheus. A separate synthetic span
and log bypass app redaction to check the Collector's masking.
Open [Grafana](http://127.0.0.1:3000) as a viewer. In Explore, select Tempo, paste the
printed trace ID and follow a span's logs link. The **Cases** and **Agent internals**
dashboards show selected-range counts and rolling rates. These queries need multiple
samples, so a single case can leave panels empty.

Set `TELEMETRY_HASH_KEY` and `GRAFANA_ADMIN_PASSWORD` before first startup to replace
the local development defaults. Outside Compose, leave `OTEL_EXPORTER_OTLP_ENDPOINT`
unset to disable export. See [ADR 0003](docs/adr/0003-monitoring-stack.md) for the API.
