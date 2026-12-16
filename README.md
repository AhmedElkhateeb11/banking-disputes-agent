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

Project rules are in `AGENTS.md` and the full specification is in `CLAUDE.md`.
