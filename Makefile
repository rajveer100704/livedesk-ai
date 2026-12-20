.PHONY: sync sync-all setup-browser test test-stress test-browser test-all lint format typecheck check demo bench

sync:
	uv sync

sync-all:
	uv sync --extra desktop --extra anthropic --extra browser --extra otel

setup-browser:
	scripts/setup_browser.sh

test:
	uv run pytest

test-stress:
	uv run pytest -m stress

test-browser:
	uv run pytest -m browser

# Everything: default + stress + browser (browser tests need `make setup-browser`).
test-all:
	uv run pytest -m "stress or browser or not (stress or browser)"

lint:
	uv run ruff check .
	uv run ruff format --check .

format:
	uv run ruff format .
	uv run ruff check --fix .

typecheck:
	uv run mypy

check: lint typecheck test-all

demo:
	uv run livedesk demo --scenario interrupt

bench:
	uv run livedesk bench --trials 30 --surface synthetic
	uv run livedesk bench --trials 30 --surface browser
