# Base image pinned by digest (python:3.12-slim). The target PC never builds: it loads the finished image.
FROM python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14

WORKDIR /app
COPY requirements.lock /app/requirements.lock
RUN pip install --no-cache-dir --require-hashes -r requirements.lock

COPY back /app/back
COPY ingestion /app/ingestion
COPY synth /app/synth
COPY mock_llm /app/mock_llm
COPY eval /app/eval
COPY contract /app/contract
COPY front /app/front
COPY presets /app/presets

# The files keep the permissions of the build machine: make them readable by the unprivileged user.
RUN chmod -R a+rX /app && useradd --system --uid 10001 --no-create-home app && mkdir -p /data && chown app /data
USER app
EXPOSE 8080
CMD ["uvicorn", "back.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8080"]
