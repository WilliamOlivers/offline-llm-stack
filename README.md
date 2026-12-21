# offline-llm-stack

A fully local assistant built on a model running on your own machine (Ollama, llama.cpp, LM Studio or vLLM).
Nothing leaves the machine: no cloud model, no API key, no account. Synthetic data only.

```
front (static page)  -->  back (FastAPI, tool loop)  -->  local model server (Ollama, llama.cpp, LM Studio, vLLM)
                               |
                               +-- tools (read-only SQL, file exports) --> SQLite / PostgreSQL
```

The model decides which tool to call; the figures, dates and statuses always come from the database, never from the model.

## Offline PC (USB delivery)

For one Ubuntu LTS PC with an NVIDIA GPU and no internet. The default model is sized for a 32 GB card.

```
make usb                          # connected machine: builds dist/offline-llm-usb, to copy onto a USB disk
sudo bash install.sh --demo       # offline PC, from the USB disk: checks, installs, starts, verifies
```

Full steps, driver, everyday commands and security limits: [deploy/README.md](deploy/README.md).
`make usb-mock` builds a small bundle with the fake model, to test the installation without a GPU.
`make check-whitelist` compares dependencies with `infra/whitelist.txt` (replace it with the real approved list).

The rest of this page is about development.

## Quick start with Ollama

```
ollama pull qwen3:8b                          # once, on a connected machine
OLLAMA_CONTEXT_LENGTH=16384 ollama serve      # terminal 1 (skip if the Ollama app is already running, see below)
make setup                                    # venv from the lock file
make load                                     # synthetic data -> SQLite
make run-ollama                               # terminal 2: back end + front on http://127.0.0.1:8080
make eval                                     # tool-call accuracy against the running back end
```

Another model: `make run-ollama OLLAMA_MODEL=qwen3:4b`. Try: "Quel est le statut du moyen A-001 ?",
"Exporte l'historique de A-004 en Excel", "Trace les heures d'arrêt de A-006".

Ollama's default context is too small for the system prompt plus the tool definitions, and the excess is cut without
an error. Always start it with `OLLAMA_CONTEXT_LENGTH` (16384 is enough), or set that variable for the Ollama app.

## Other local model servers

The back end talks to any local server that exposes `/v1/chat/completions` with tool calling:

| Server | `LLM_BASE_URL` | `LLM_MODEL` | Notes |
|---|---|---|---|
| Ollama | `http://127.0.0.1:11434` | tag, e.g. `qwen3:8b` | Set `OLLAMA_CONTEXT_LENGTH` (see above) |
| llama.cpp | `http://127.0.0.1:8081` | `auto` | Start `llama-server --jinja --port 8081 -m model.gguf`; without `--jinja` the model never sees the tools |
| LM Studio | `http://127.0.0.1:1234` | `auto` or the model id | Turn on the local server |
| vLLM (NVIDIA GPU) | `http://127.0.0.1:8001` | the served model name | See the Docker profile `gpu` |

Example: `DATABASE_URL=sqlite:///data/app.db LLM_BASE_URL=http://127.0.0.1:8081 LLM_MODEL=auto FRONT_DIR=front .venv/bin/python -m uvicorn back.main:create_app --factory --port 8080`

| Variable | Default | Role |
|---|---|---|
| `LLM_BASE_URL` | `http://localhost:8001` | Local model server; a trailing `/v1` is accepted |
| `LLM_MODEL` | `local-model` | Model name; `auto` = first model the server lists |
| `LLM_TIMEOUT` | `120` | Seconds per model call; raise it on CPU-only machines |
| `LLM_TEMPERATURE` | `0.2` | Sampling temperature |
| `LLM_EXTRA_BODY` | empty | JSON added to each request for server options, e.g. `{"chat_template_kwargs":{"enable_thinking":false}}` (llama.cpp / vLLM) |
| `MAX_TOOL_ROUNDS` | `5` | Tool calls allowed per question |

**Choosing a model:** use one trained for tool calling: Qwen3, Qwen2.5, Llama 3.1+ or Mistral Small. The back end handles
the usual quirks of local models: `<think>` reasoning is removed from answers, and tool calls written as text
(`<tool_call>{...}</tool_call>` or bare JSON) are recovered when they name a known tool. Reasoning models are slower:
qwen3:4b on a laptop takes about 30 s to 2.5 min per question.

## Without a model (development)

`make run-mock` (terminal 1) starts a deterministic fake model server on :8001, then `make run` (terminal 2).
`make test` runs the tests against the same fake model, with no GPU and no download.

## Docker (development)

`cp .env.example .env`, set the values, then `docker compose up -d --build`. Pick the model server with `COMPOSE_PROFILES`:

- `ollama`: Ollama in a container, with a pinned `OLLAMA_TAG`. Models go in `./models/ollama` (copy `~/.ollama` from a machine where you ran `ollama pull`). Set `LLM_BASE_URL=http://ollama:11434` and `LLM_MODEL` to the tag.
- `gpu`: vLLM with a pinned `VLLM_TAG` and model weights in `./models`.
- empty: the model server runs on the host (Ollama app, llama.cpp, LM Studio), at `LLM_BASE_URL=http://host.docker.internal:PORT`. On macOS use this option, because Docker cannot use the Apple GPU.
- `mock`: the fake model server.

The database and the model server sit on a network with no outbound access. The back end is published on `127.0.0.1` only.

## Data and datasets

Every row in the database belongs to a **dataset**. The model's tools only read rows of datasets that are
switched on (the `visible_*` views), so you choose what the model sees on the **Données** page
(`/data.html`, database icon in the sidebar): show or hide a dataset instantly, or delete it with its rows.

- `make load` (re)loads the synthetic files into the dataset "Données initiales" (`--dataset NAME` for another one).
  An asset id belongs to one dataset only: loading the same ids into a second dataset is refused.
- The schema is managed by numbered migrations in `back/migrations/`, applied automatically at start-up
  (or `make migrate`). Never edit an applied file: add the next number.

## Ingestion pipelines

A pipeline is a small graph of nodes that turns an uploaded file into rows **awaiting human review**
(nothing reaches the model's data without validation):

| Node | Input → output | Does |
|---|---|---|
| `file_source` | file → rows / text / image | Reads CSV, Excel, Word, PDF (text), TXT/MD, PNG/JPEG |
| `map_columns` | rows → rows | Renames file columns to the target table's columns |
| `llm_extract` | text → rows | The extraction model fills the target table's schema (structured output) |
| `vlm_extract` | image → rows | Same with a vision model (fiches, photos, scans) |
| `to_staging` | rows → staging | Validates and normalises each row (French dates, "3,5 h"), records its provenance |

- `make worker` processes queued runs (next to `make run-ollama`). In Docker, the `worker` service scales with
  `--scale worker=N`. A crashed worker's run is picked up again after 10 minutes; model outages are retried 3 times.
- Files are stored once by content hash; the same file through the same pipeline version is not processed twice.
- Pipeline versions are immutable, so every staged row can be traced to its file, pipeline version, model and prompt.
- Settings: `EXTRACT_MODEL`, `VISION_MODEL`, `EXTRACT_EXTRA_BODY`, `MAX_UPLOAD_MB` (see `.env.example`).
- API: `/v1/node-types`, `/v1/uploads`, `/v1/pipelines`, `/v1/runs` (see `contract/openapi.yaml`). Review and
  publishing (staging → dataset) come next.

## Layout

| Folder | Role |
|---|---|
| `contract/` | Front/back contract (`openapi.yaml`, checked against the code by a test) |
| `back/` | API, tool loop, local model client, tools, datasets, migrations, audit log |
| `front/` | Static chat page, no external library |
| `mock_llm/` | Deterministic fake model server for development and tests |
| `ingestion/`, `synth/` | Parsers, database loading, synthetic data generator |
| `eval/` | Tool-call accuracy and latency measurement |
| `deploy/` | USB bundle, offline installation, production Compose file |
| `infra/`, `scripts/` | Approved list and its check |
