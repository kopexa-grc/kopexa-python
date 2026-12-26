.PHONY: check generate bench

check:
	uv run ruff format --check
	uv run ruff check
	uv run mypy
	uv run coverage run -m pytest -q
	uv run coverage report

generate:
	uv run python scripts/generate.py

bench:
	uv run python benchmarks/bench.py
