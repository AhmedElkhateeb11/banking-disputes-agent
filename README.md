# NileTrust dispute agent

An agentic workbench that helps a fictional bank's analysts investigate disputed card transactions. All data is synthetic.

**Status:** early build. One agent with every tool investigates cases against the mock bank. Three agents, the approval screen and the traffic simulator come next.

## Run it
Needs Docker.
```
docker compose up --build --wait
curl http://127.0.0.1:8080/healthz
```
No configuration is required. To set your own database password before the first start, copy `.env.example` to `.env`.

The analysts' screen is at http://127.0.0.1:8501. The local passcode is `local-analyst-only`; set
`ANALYST_PASSCODE` in `.env` for anything else. The case list is empty until cases are opened.
`.\scripts\human\session.ps1` opens five example cases.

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

### Evaluate the single agent

The evaluation runs on your PC, the bank in Docker and the model on Colab ([how to start it](docs/runbooks/colab.md)).
Every model answer is saved in `results/model_answers/` and committed, so repeating the same run needs no GPU: leave `MODEL_URL` unset.
These are the bank's local development defaults, not real secrets.

```powershell
docker compose -f docker-compose.yml -f compose.eval.yml up --build --wait banking
$env:BANK_ENV = 'development'; $env:BANK_HMAC_KEY = 'local-signing-only'
$env:BANK_OWNER_PASSWORD = 'local-owner-only'
$env:PGHOST = '127.0.0.1'; $env:PGPORT = '8011'; $env:PGDATABASE = 'niletrust'
$env:MODEL_URL = 'http://127.0.0.1:8000'
uv run python -m evals.run --split dev --agent evals.live:single
```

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

## Banking tools

The local Compose stack exposes banking only at `http://banking:8000/mcp/` on its internal
network. Before starting outside local development, set `BANK_ENV=production` and supply
independent random values for `BANK_HMAC_KEY`, `BANK_OWNER_PASSWORD`, `BANK_READER_PASSWORD`
and `BANK_ACTOR_PASSWORD`. Replace the existing Postgres and monitoring defaults too.
Postgres creates roles on first startup. For an older volume, recreate the postgres container
with the new environment, then run this once before starting the remaining services.

```powershell
docker compose up -d --wait postgres
docker compose exec postgres psql -v ON_ERROR_STOP=1 -U niletrust -d niletrust -f /docker-entrypoint-initdb.d/002_roles.sql
```

For a local smoke run, enable faults and provide a temporary admin key in the same PowerShell
session. The smoke runner creates a synthetic case and a copy of a purchase per run.

```powershell
$env:FAULTS_ENABLED = '1'
$env:FAULT_ADMIN_KEY = .venv\Scripts\python.exe -c "import secrets; print(secrets.token_hex())"
docker compose up --build --wait banking
docker compose --profile smoke run --build --rm tools-smoke
docker compose exec banking python -m scripts.inject_fault fraud slow --count 1
docker compose exec banking python -m scripts.inject_fault fraud clear
$env:FAULTS_ENABLED = '0'
Remove-Item Env:FAULT_ADMIN_KEY
docker compose up -d banking
```

Modes are `timeout`, `slow`, `error_500`, `empty`, `wrong_schema`, `malformed_json` and
`clear`. Optional flags are `--tool NAME`, `--count N` and `--duration SECONDS`.
The admin endpoint is disabled by default. Run database tests only with a disposable
`TEST_DATABASE_URL` whose user can create extensions and roles and switch into them.

Use `await Client(case_id, role).call(tool, params)` from `services.tools.client`.
Amounts are decimal strings. For a pending action the analyst UI calls
`issue_approval(db, case_id, proposal_id, analyst)` in an owner transaction.
After commit, call the same tool and arguments with `approval` and a fresh idempotency key.
See [ADR 0004](docs/adr/0004-tool-layer.md) for trust boundaries and case intake.
