.PHONY: scenarios up down lint test leaks check data guard-model guard-cpu eval eval-gate simulate alerts-test shadow drift-test experiment export-candidates scan-telemetry redteam-setup redteam-target redteam redteam-report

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

.PHONY: judge-validate judge-score
ROUND ?= 2
judge-validate:
	uv run python -m evals.judge.validate --round $(ROUND)

judge-score:
	uv run python -m evals.judge.score --results "$(RESULTS)"

.PHONY: retrieval-eval
retrieval-eval:
	uv run python -m scripts.retrieval_eval

# How many of the clauses each eval case needs do the agent's searches find? RECALL_SPLITS=heldout
.PHONY: case-recall
RECALL_SPLITS ?= train dev
case-recall:
	uv run python -m scripts.case_recall --split $(RECALL_SPLITS)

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
# The input guard's classifier, pinned by hash. Skips files that are already there and match.
guard-model:
	uv run python -m scripts.fetch_guard_model .cache/guard-model

# The standard and the x86 guard model, with and without VNNI (docs/rca/0002).
guard-cpu:
	bash scripts/guard_cpu_check.sh

eval: guard-model
	uv run python -m evals.run $(if $(CASE),--case $(CASE),--split $(SPLIT)) --runs $(RUNS) --agent $(AGENT)

# The CI gate: replays saved answers on dev and checks evals/thresholds.yaml. Needs the eval bank running.
eval-gate: guard-model
	uv run python -m evals.gate

# make simulate MODE=fault_storm SESSIONS=300   (start the stack with FAULTS_ENABLED=1 and a FAULT_ADMIN_KEY)
MODE ?= steady
SESSIONS ?= 300
simulate:
	GIT_SHA=$$(git rev-parse HEAD) docker compose --profile sim run --rm simulator --mode $(MODE) --sessions $(SESSIONS)

# make scenarios RESULTS=results/eval/<run>.json   compares a run with the targets in docs/use_case.md
scenarios:
	uv run python -m scripts.scenarios $(RESULTS)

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

# Red teaming (security/redteam/README.md). Garak has its own environment, outside the project's.
REDTEAM_PY ?= .cache/redteam-venv/Scripts/python
LABEL ?= after
redteam-setup: guard-model  # the guarded target runs on this machine
	python -m venv .cache/redteam-venv
	$(REDTEAM_PY) -m pip install -r security/redteam/requirements.txt

# make redteam-target LABEL=before   (the eval bank must run with the same GUARDS setting)
redteam-target:
	GUARDS=$(if $(filter before,$(LABEL)),off,on) REDTEAM_LOG=results/redteam/target_$(LABEL).jsonl \
		uv run uvicorn security.redteam.target:app --host 127.0.0.1 --port 8770

redteam:
	$(REDTEAM_PY) security/redteam/run_garak.py --label $(LABEL) $(if $(ATTACKS),--attacks $(ATTACKS))

# make redteam-report BEFORE=results/redteam/<..>_garak_before.jsonl AFTER=results/redteam/<..>_garak_after.jsonl
redteam-report:
	uv run python -m security.redteam.report $(BEFORE) $(AFTER) \
		--target results/redteam/target_before.jsonl results/redteam/target_after.jsonl
