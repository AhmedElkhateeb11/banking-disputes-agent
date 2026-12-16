.PHONY: up down lint test leaks check data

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
