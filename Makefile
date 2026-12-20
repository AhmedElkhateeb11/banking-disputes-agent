.PHONY: up down lint test leaks check data eval simulate alerts-test

up:
	docker compose up --build --wait

down:
	docker compose down

lint:
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy

test:
	uv run pytest -q

leaks:
	uv run python -m scripts.check_leaks

check: lint test leaks

data:
	uv run python -m scripts.generate_world
	uv run python -m scripts.generate_disputes

# make eval CASE=path/to/new_case.json   or   make eval SPLIT=heldout RUNS=5
SPLIT ?= dev
RUNS ?= 1
AGENT ?= always-escalate
eval:
	uv run python -m evals.run $(if $(CASE),--case $(CASE),--split $(SPLIT)) --runs $(RUNS) --agent $(AGENT)

# make simulate MODE=fault_storm SESSIONS=300   (start the stack with FAULTS_ENABLED=1 and a FAULT_ADMIN_KEY)
MODE ?= steady
SESSIONS ?= 300
simulate:
	GIT_SHA=$$(git rev-parse HEAD) docker compose --profile sim run --rm simulator --mode $(MODE) --sessions $(SESSIONS)

# Checks every alert rule against fixed data.
alerts-test:
	docker run --rm -v "$(CURDIR)/monitoring:/m:ro" -w /m --entrypoint promtool prom/prometheus:v3.17.0 test rules alerts.test.yaml
