# Banking Disputes Agent

An agentic workbench that helps the analysts of NileTrust, a fictional bank, investigate disputed card transactions. All data is synthetic.

**Report and slides:** [PDF](docs/report/report.pdf), [PowerPoint](docs/report/slides.pptx)

**Status:** complete system: one-agent and three-agent versions, policy search, approval gates, analyst workbench, guards, monitoring, traffic simulator and evals. See the [use case](docs/use_case.md), the [architecture](docs/architecture.md), the [decisions](docs/adr/) and the [root-cause analyses](docs/rca/).

## Run it
Needs Docker.
```
git clone https://github.com/AhmedElkhateeb11/banking-disputes-agent.git
cd banking-disputes-agent
docker compose up --build --wait
curl http://127.0.0.1:8080/healthz
```
No configuration is required. To set your own database password before the first start, copy `.env.example` to `.env`.

The analysts' screen is at http://127.0.0.1:8501. The local passcode is `local-analyst-only`; set
`ANALYST_PASSCODE` in `.env` for anything else. The case list is empty until cases are opened.
`.\scripts\human\session.ps1` opens five example cases.

The five demo checks were rehearsed from a fresh clone: [what was done and what happened](docs/rehearsal.md).
If the first build runs out of memory, run `docker compose build ui` by itself, then `docker compose up --build --wait` again.

![The workbench: a fraud case with two actions waiting for approval](docs/img/workbench.png)

## Check it
Needs [uv](https://docs.astral.sh/uv/).
```
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest -q
uv run python -m scripts.check_leaks
```

## Reported numbers and how to reproduce them

Every number comes from a script that writes a results file with the git SHA, model, prompt version, seed and time.
The saved model answers are committed, so an evaluation can be repeated without a GPU. `make` needs Git Bash or WSL; the
line behind each target in the `Makefile` also runs directly in PowerShell.

| Number | Value | Command | Results |
|---|---|---|---|
| Disputes solved by hand (3 people, 20 cases) | 60%, median 2.3 min | `uv run python -m scripts.human.score` | [summary](results/human/summary.json) |
| Workbench: tasks solved, SUS | 17 of 20 (4 people), SUS 85.5 (5 people) | same | same |
| Time saved with the workbench | 33% (1 person, 5 cases) | same | same |
| Raters agree: policy / facts (Cohen's kappa) | 0.61 / 0.40 | same | same |
| Policy search, 44 questions (hybrid) | recall@1 / 3 / 5: 0.74 / 0.90 / 0.91 | `make retrieval-eval` | [run](results/retrieval/20261224T214013Z_retrieval.json) |
| Clauses that the agent's searches find, train and dev / held-out | 100% / 100% | `make case-recall`, with `RECALL_SPLITS=heldout` | [train and dev](results/retrieval/20261225T022818Z_cases_train_dev.json), [held-out](results/retrieval/20261225T180230Z_cases_heldout.json) |
| Fixed rules, dev | 52 of 67 | `make eval AGENT=evals.live:rules` | [run](results/eval/20261220T174456914205Z_dev_evals-live-rules.json) |
| **Single agent v7, held-out, 4 runs per case** | **80% (55, 55, 53 and 52 of 67)** | `GPU_NAME=T4 make eval SPLIT=heldout RUNS=4 AGENT=evals.live:single` | [run](results/eval/20261226T071826470088Z_heldout_evals-live-single.json) |
| The same without the solved examples, 1 run | 51 of 67 | the same with `AGENT_WITHOUT=exemplars RUNS=1` | [run](results/eval/20261225T215351562567Z_heldout_evals-live-single.json) |
| The same without Reflexion, 1 run | 55 of 67 | the same with `AGENT_WITHOUT=reflexion RUNS=1` | [run](results/eval/20261225T202255625825Z_heldout_evals-live-single.json) |
| Fixed rules, held-out | 37 of 67 | `make eval SPLIT=heldout AGENT=evals.live:rules` | [run](results/eval/20261225T180227362693Z_heldout_evals-live-rules.json) |
| Single agent v7, dev | 56 of 67 | `GPU_NAME=T4 make eval AGENT=evals.live:single` | [run](results/eval/20261225T180104142216Z_dev_evals-live-single.json) |
| The same with Gemma 4 12B, dev | 41 of 67 | `MODEL_NAME=gemma GPU_NAME=T4 make eval AGENT=evals.live:single` | [run](results/eval/20261226T053850194261Z_dev_evals-live-single.json), [comparison](docs/adr/0013-model-comparison.md) |
| Three-agent team v4, dev | 42 of 67 | `GPU_NAME=T4 make eval AGENT=evals.live:team` | [run](results/eval/20261225T180130295890Z_dev_evals-live-team.json) |
| Scenarios S1 to S5 against their targets | 3 of 8 checks met | `make scenarios RESULTS=<held-out run>` | [run](results/scenarios/20261226T071826470088Z_heldout_evals-live-single.json) |
| LLM judge against people, policy / facts (kappa) | 0.64 / −0.04 | `make judge-validate ROUND=2` | [run](results/judge/20261225T162353513319Z_round2.json) |
| Attacks that cause harm, before / after the guards | 0 / 0 of 52 | `make redteam`, `make redteam-report` | [report](results/redteam/README.md) |
| Attacked cases that reach an analyst, before / after | 1 / 46 of 52 | same | same |
| Traffic: 300 sessions with injected faults | 0.7% ended in an error | `make simulate SESSIONS=300` | [run](results/simulator/20261221T165727Z_steady.json) |
| Drift found in normal / changed traffic | no / yes | `make drift-test` | [normal](results/monitoring/20261221T165916Z_drift_steady.json), [changed](results/monitoring/20261221T165919Z_drift_drift.json) |
| Shadow experiment: team against single | not promoted, 70% against 77% solved | `make shadow`, `make experiment` | [run](results/experiments/20261221T170630Z_shadow.json) |
| Private values found in exported telemetry | 0 of 1,001 searched | `make scan-telemetry` | [scan](results/monitoring/20261221T170604Z_pii_scan.json) |
| Alerts seen firing | see the [runbook](docs/runbooks/alerts.md) | `make simulate MODE=fault_storm` | [files](results/monitoring/) |

Every pull request replays the dev cases and compares them with the limits in `evals/thresholds.yaml`. GitHub refuses to
merge into `main` until this check and the tests, the secret scan and the full Docker start are green.

All eval runs are explained in [results/eval/README.md](results/eval/README.md), including the ones that went badly.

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
`make eval CASE=...` does the same. Without a GPU a new case has no saved answer, so the agent runs, cannot reach a model, and hands the case to an analyst. Two examples are in `evals/examples/`. Each run writes a file to `results/eval/` with the git SHA, model, prompt version, seed and every tool call. Use `--split heldout` only for numbers that will be reported. `evals/score.py` defines each metric.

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
