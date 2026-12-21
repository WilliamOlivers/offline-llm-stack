PY = .venv/bin/python
PIP = .venv/bin/pip

.PHONY: setup lock synth migrate load run-mock run run-ollama worker test eval check-whitelist usb usb-mock load-docker

# Rebuilds .venv from scratch (--clear), so a broken or stale venv is repaired too.
# Interpreter: make setup PYTHON=/path/to/python3.12 (3.12+, like the Docker image; run it outside any active venv).
PYTHON ?= python3
setup:
	@$(PYTHON) -c 'import os, sys; v = sys.version_info; \
	assert v >= (3, 12), f"Python 3.12+ required, {sys.executable} is {v.major}.{v.minor}: use make setup PYTHON=..."; \
	assert not sys.prefix.startswith(os.path.abspath(".venv")), "deactivate the project venv first (run: deactivate)"'
	$(PYTHON) -m venv --clear .venv
	$(PY) -m pip install --quiet --upgrade pip
	$(PY) -m pip install -r requirements-dev.lock

# Needs uv (pip install uv). Targets Python 3.12 / Linux, like the Docker image.
lock:
	uv pip compile --generate-hashes requirements.in -o requirements.lock --python-version 3.12 --python-platform x86_64-manylinux_2_28
	uv pip compile --generate-hashes requirements-dev.in -o requirements-dev.lock --python-version 3.12 --python-platform x86_64-manylinux_2_28

synth:
	$(PY) -m synth.generate --out data/synth

migrate:
	$(PY) -m back.migrate --db sqlite:///data/app.db

load: synth
	$(PY) -m ingestion.load --data data/synth --db sqlite:///data/app.db

run-mock:
	$(PY) -m uvicorn mock_llm.server:create_app --factory --port 8001

# Back end + front on http://127.0.0.1:8080 (start run-mock in another terminal first)
run:
	DATABASE_URL=sqlite:///data/app.db LLM_BASE_URL=http://127.0.0.1:8001 FRONT_DIR=front \
	$(PY) -m uvicorn back.main:create_app --factory --port 8080

# Back end against a local Ollama (ollama serve; ollama pull $(OLLAMA_MODEL)). Override: make run-ollama OLLAMA_MODEL=llama3.1:8b
# PRESET=fast|baseline loads presets/<name>.env first (model, temperature, extra body, tool rounds...).
OLLAMA_MODEL ?= qwen3:8b
PRESET ?=
run-ollama:
	$(if $(PRESET),set -a; . presets/$(PRESET).env; set +a;) \
	DATABASE_URL=sqlite:///data/app.db LLM_BASE_URL=http://127.0.0.1:11434 LLM_MODEL="$${LLM_MODEL:-$(OLLAMA_MODEL)}" LLM_TIMEOUT="$${LLM_TIMEOUT:-300}" FRONT_DIR=front \
	$(PY) -m uvicorn back.main:create_app --factory --port 8080

# Pipeline worker (processes queued ingestion runs). Start it next to run / run-ollama; more workers = more throughput.
# Extraction runs with thinking off by default (EXTRACT_EXTRA_BODY), which is much faster on Ollama.
EXTRACT_EXTRA_BODY ?= {"reasoning_effort":"none"}
worker:
	DATABASE_URL=sqlite:///data/app.db LLM_BASE_URL=http://127.0.0.1:11434 LLM_MODEL=$(OLLAMA_MODEL) LLM_TIMEOUT=300 \
	EXTRACT_EXTRA_BODY='$(EXTRACT_EXTRA_BODY)' $(PY) -m back.worker

test:
	$(PY) -m pytest

eval:
	$(PY) -m eval.run_eval --base-url http://127.0.0.1:8080

check-whitelist:
	$(PY) scripts/check_whitelist.py

# Offline delivery: builds dist/offline-llm-usb, to copy onto the USB disk (see deploy/README.md).
usb:
	bash deploy/bundle.sh

# Same, with the fake model: small, no GPU needed. Used to test the installation itself.
usb-mock:
	MOCK=1 bash deploy/bundle.sh

load-docker:
	docker compose run --rm -e PYTHONPATH=/app back sh -c 'python -m synth.generate --out /tmp/synth && python -m ingestion.load --data /tmp/synth --db "$$DATABASE_URL"'
