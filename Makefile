.PHONY: sync sync-all setup-browser setup-audio setup-stt test-hardware test test-stress test-browser test-all lint format typecheck check demo bench

sync:
	uv sync

sync-all:
	uv sync --extra desktop --extra anthropic --extra browser --extra otel --extra audio

setup-browser:
	scripts/setup_browser.sh

setup-audio:
	scripts/setup_audio.sh

# Local STT engine (faster-whisper) + the LibriSpeech evaluation corpus (~9 MB, cached
# under ~/.cache/livedesk, never in the repo). Models download on first use.
setup-stt:
	uv sync --inexact --extra stt
	uv run --with pyarrow python scripts/fetch_stt_corpus.py

test:
	uv run pytest

test-stress:
	uv run pytest -m stress

test-browser:
	uv run pytest -m browser

# Everything: default + stress + browser (browser tests need `make setup-browser`).
# Real microphone/speaker on this machine (needs `make setup-audio`). Opening the
# microphone also needs consent: LIVEDESK_ALLOW_MIC=1 make test-hardware
test-hardware:
	uv run pytest -m hardware -v

test-all:
	uv run pytest -m "(stress or browser or not (stress or browser)) and not hardware"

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
