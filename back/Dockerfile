FROM python:3.12-slim

# OFFLINE=1 installs from ./dist/wheels only (no network); otherwise from the package index.
ARG OFFLINE=0
WORKDIR /app

RUN --mount=type=bind,source=.,target=/ctx \
    if [ "$OFFLINE" = "1" ]; then \
      pip install --no-cache-dir --no-index --find-links=/ctx/dist/wheels -r /ctx/requirements.lock; \
    else \
      pip install --no-cache-dir -r /ctx/requirements.lock; \
    fi

COPY back /app/back
COPY ingestion /app/ingestion
COPY synth /app/synth
COPY mock_llm /app/mock_llm
COPY eval /app/eval
COPY contract /app/contract
COPY front /app/front
COPY presets /app/presets

RUN useradd --system --no-create-home app && mkdir -p /data && chown app /data
USER app
EXPOSE 8080
CMD ["uvicorn", "back.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8080"]
