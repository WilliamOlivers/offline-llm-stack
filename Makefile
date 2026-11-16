PY = .venv/bin/python
PIP = .venv/bin/pip

.PHONY: setup lock synth load run-mock run run-ollama test eval check-whitelist bundle install-offline load-docker

setup:
	python3 -m venv .venv
	$(PIP) install -r requirements-dev.lock

# Needs uv (pip install uv). Targets Python 3.12 / Linux, like the Docker image.
lock:
	uv pip compile requirements.in -o requirements.lock --python-version 3.12 --python-platform x86_64-manylinux_2_28
	uv pip compile requirements-dev.in -o requirements-dev.lock --python-version 3.12 --python-platform x86_64-manylinux_2_28

synth:
	$(PY) -m synth.generate --out data/synth

load: synth
	$(PY) -m ingestion.load --data data/synth --db sqlite:///data/app.db

run-mock:
	$(PY) -m uvicorn mock_llm.server:create_app --factory --port 8001

# Back end + front on http://127.0.0.1:8080 (start run-mock in another terminal first)
run:
	DATABASE_URL=sqlite:///data/app.db LLM_BASE_URL=http://127.0.0.1:8001 FRONT_DIR=front \
	$(PY) -m uvicorn back.main:create_app --factory --port 8080

# Back end against a local Ollama (ollama serve; ollama pull $(OLLAMA_MODEL)). Override: make run-ollama OLLAMA_MODEL=llama3.1:8b
OLLAMA_MODEL ?= qwen3:8b
run-ollama:
	DATABASE_URL=sqlite:///data/app.db LLM_BASE_URL=http://127.0.0.1:11434 LLM_MODEL=$(OLLAMA_MODEL) LLM_TIMEOUT=300 FRONT_DIR=front \
	$(PY) -m uvicorn back.main:create_app --factory --port 8080

test:
	$(PY) -m pytest

eval:
	$(PY) -m eval.run_eval --base-url http://127.0.0.1:8080

check-whitelist:
	$(PY) scripts/check_whitelist.py

bundle:
	bash scripts/bundle.sh

install-offline:
	bash scripts/install_offline.sh

load-docker:
	docker compose run --rm -e PYTHONPATH=/app back sh -c "python -m synth.generate --out /tmp/synth && python -m ingestion.load --data /tmp/synth --db \"$$DATABASE_URL\""
