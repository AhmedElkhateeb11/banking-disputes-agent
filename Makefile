.PHONY: up down lint test leaks check data eval eval-gate simulate alerts-test shadow drift-test experiment export-candidates scan-telemetry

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

.PHONY: retrieval-eval
retrieval-eval:
	uv run python -m scripts.retrieval_eval

.PHONY: purge-memory
purge-memory:
	uv run python -m scripts.purge_memory

data:
	uv run python -m scripts.generate_world
	uv run python -m scripts.generate_disputes

# make eval CASE=path/to/new_case.json   or   make eval SPLIT=heldout RUNS=5
SPLIT ?= dev
RUNS ?= 1
AGENT ?= always-escalate
eval:
	uv run python -m evals.run $(if $(CASE),--case $(CASE),--split $(SPLIT)) --runs $(RUNS) --agent $(AGENT)

# The CI gate: replays saved answers on dev and checks evals/thresholds.yaml. Needs the eval bank running.
eval-gate:
	uv run python -m evals.gate

# make simulate MODE=fault_storm SESSIONS=300   (start the stack with FAULTS_ENABLED=1 and a FAULT_ADMIN_KEY)
MODE ?= steady
SESSIONS ?= 300
simulate:
	GIT_SHA=$$(git rev-parse HEAD) docker compose --profile sim run --rm simulator --mode $(MODE) --sessions $(SESSIONS)

# Checks every alert rule against fixed data.
alerts-test:
	docker run --rm -v "$(CURDIR)/monitoring:/m:ro" -w /m --entrypoint promtool prom/prometheus:v3.17.0 test rules alerts.test.yaml

OPS = GIT_SHA=$$(git rev-parse HEAD) docker compose --profile sim run --rm ops
MINUTES ?= 60

# The team works a copy of every case (start the stack with --profile shadow), then the versions are compared.
shadow:
	GIT_SHA=$$(git rev-parse HEAD) docker compose --profile sim --profile shadow run --rm simulator --shadow --mode steady --sessions $(SESSIONS)

# make experiment RUN=results/simulator/<shadow run>.json
experiment:
	uv run python -m simulator.experiment $(RUN)

# make drift-test REFERENCE=results/simulator/<normal>.json CURRENT=results/simulator/<new>.json
drift-test:
	$(OPS) simulator.drift $(REFERENCE) $(CURRENT) --publish

export-candidates:
	$(OPS) scripts.export_candidates --minutes $(MINUTES)

scan-telemetry:
	$(OPS) scripts.scan_telemetry --minutes $(MINUTES)
