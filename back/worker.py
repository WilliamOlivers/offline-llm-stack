"""Pipeline worker: claims queued runs from the database and executes them node by node.

Scaling: start more workers (same image, `python -m back.worker`). A run is claimed by a conditional UPDATE
(status = 'queued' -> 'running'), so two workers never take the same run. A worker that dies mid-run stops
sending heartbeats; its run is re-queued after STALE_AFTER and retried (up to MAX_ATTEMPTS).
Retries re-run the whole graph: node outputs are cheap to recompute and to_staging replaces its rows.

Usage: python -m back.worker [--once]
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import socket
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import httpx
from sqlalchemy import text
from sqlalchemy.engine import Engine

from . import pipelines
from .config import Settings
from .llm import LLMClient, LLMError
from .nodes import REGISTRY, NodeContext, NodeError, preview
from .uploads import UploadStore

log = logging.getLogger("worker")
MAX_ATTEMPTS = 3
STALE_AFTER = timedelta(minutes=10)
RETRY_DELAY = timedelta(seconds=30)
TRANSIENT = (LLMError, httpx.HTTPError, TimeoutError, ConnectionError)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _ts(dt: datetime | None = None) -> str:
    return (dt or _now()).isoformat(timespec="seconds")


def recover_stale(engine: Engine, now: datetime | None = None) -> int:
    """Re-queue runs whose worker stopped sending heartbeats (or fail them when out of attempts)."""
    cutoff = _ts((now or _now()) - STALE_AFTER)
    with engine.begin() as conn:
        failed = conn.execute(
            text("UPDATE runs SET status = 'failed', error = 'worker lost (no heartbeat)', finished_at = :t "
                 "WHERE status = 'running' AND heartbeat_at < :c AND attempts >= :max"),
            {"t": _ts(now), "c": cutoff, "max": MAX_ATTEMPTS},
        ).rowcount
        requeued = conn.execute(
            text("UPDATE runs SET status = 'queued', worker = NULL WHERE status = 'running' AND heartbeat_at < :c AND attempts < :max"),
            {"c": cutoff, "max": MAX_ATTEMPTS},
        ).rowcount
    return failed + requeued


def claim(engine: Engine, worker_id: str) -> int | None:
    """Take the oldest queued run. Safe with concurrent workers: the UPDATE re-checks the status."""
    for _ in range(5):
        with engine.begin() as conn:
            run_id = conn.execute(
                text("SELECT id FROM runs WHERE status = 'queued' AND (not_before IS NULL OR not_before <= :now) ORDER BY id LIMIT 1"),
                {"now": _ts()},
            ).scalar()
            if run_id is None:
                return None
            now = _ts()
            taken = conn.execute(
                text("UPDATE runs SET status = 'running', worker = :w, attempts = attempts + 1, started_at = :t, heartbeat_at = :t, error = NULL "
                     "WHERE id = :id AND status = 'queued'"),
                {"w": worker_id, "t": now, "id": run_id},
            ).rowcount
            if taken == 1:
                return run_id
    return None  # lost the race five times: let the next poll try again


def _set_node(engine: Engine, run_id: int, node_id: str, **fields: Any) -> None:
    cols = ", ".join(f"{k} = :{k}" for k in fields)
    with engine.begin() as conn:
        conn.execute(text(f"UPDATE node_runs SET {cols} WHERE run_id = :r AND node_id = :n"), {**fields, "r": run_id, "n": node_id})


def execute(engine: Engine, run_id: int, uploads: UploadStore, llm_factory: Callable[[str | None, bool], LLMClient]) -> str:
    """Run every node of the run's pipeline version; return the final run status."""
    with engine.connect() as conn:
        run = dict(conn.execute(text("SELECT * FROM runs WHERE id = :id"), {"id": run_id}).mappings().one())
    pipeline = pipelines.get(engine, run["pipeline_id"], run["version"])
    upload = uploads.get(run["upload_id"])
    graph = pipeline["graph"] if pipeline else None

    def heartbeat() -> None:
        with engine.begin() as conn:
            conn.execute(text("UPDATE runs SET heartbeat_at = :t WHERE id = :id"), {"t": _ts(), "id": run_id})

    def finish(status: str, error: str | None = None) -> str:
        # Re-queued after a transient error: wait 30 s, then 60 s, so a model-server restart doesn't burn every attempt.
        not_before = _ts(_now() + RETRY_DELAY * 2 ** (run["attempts"] - 1)) if status == "queued" else None
        with engine.begin() as conn:
            conn.execute(
                text("UPDATE runs SET status = :s, error = :e, finished_at = :t, worker = NULL, not_before = :nb WHERE id = :id"),
                {"s": status, "e": error, "t": _ts() if status in ("succeeded", "failed") else None, "nb": not_before, "id": run_id},
            )
        return status

    if graph is None or upload is None:
        return finish("failed", "pipeline version or file missing")
    node_order = pipelines.order(graph)
    by_id = {n["id"]: n for n in graph["nodes"]}
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM node_runs WHERE run_id = :r"), {"r": run_id})
        conn.execute(
            text("INSERT INTO node_runs (run_id, node_id, status) VALUES (:r, :n, 'pending')"),
            [{"r": run_id, "n": nid} for nid in node_order],
        )
    provenance = {
        "upload_id": upload["id"],
        "filename": upload["filename"],
        "pipeline_id": run["pipeline_id"],
        "pipeline_version": run["version"],
        "run_id": run_id,
    }
    outputs: dict[str, dict[str, Any]] = {}
    for nid in node_order:
        spec = by_id[nid]
        node_type = REGISTRY[spec["type"]]
        parent = pipelines.parent_of(graph, nid)
        inp = outputs.get(parent) if parent else None
        _set_node(engine, run_id, nid, status="running", started_at=_ts())
        try:
            if parent and inp["kind"] not in node_type.accepts:
                raise NodeError(f"{node_type.label} attend {'/'.join(node_type.accepts)}, reçoit {inp['kind']}")
            ctx = NodeContext(engine, run_id, nid, upload, lambda: uploads.read(upload["id"]), llm_factory, heartbeat, provenance)
            outputs[nid] = node_type.fn(ctx, node_type.config.model_validate(spec["config"]), inp)
        except Exception as exc:  # noqa: BLE001 - every failure is recorded on the node, nothing escapes silently
            transient = isinstance(exc, TRANSIENT)
            message = f"{type(exc).__name__}: {exc}" if not isinstance(exc, NodeError) else str(exc)
            _set_node(engine, run_id, nid, status="error", error=message[:2000], finished_at=_ts())
            with engine.begin() as conn:
                conn.execute(text("UPDATE node_runs SET status = 'skipped' WHERE run_id = :r AND status = 'pending'"), {"r": run_id})
            if not isinstance(exc, (NodeError, *TRANSIENT)):
                log.exception("unexpected error in run %s node %s", run_id, nid)
            if transient and run["attempts"] < MAX_ATTEMPTS:
                return finish("queued", f"{nid}: {message[:500]} (nouvelle tentative)")
            return finish("failed", f"{nid}: {message[:1000]}")
        _set_node(engine, run_id, nid, status="ok", finished_at=_ts(), preview=json.dumps(preview(outputs[nid]), ensure_ascii=False, default=str))
        heartbeat()
    return finish("succeeded")


def make_llm_factory(settings: Settings, sync_transport: httpx.BaseTransport | None = None) -> Callable[[str | None, bool], LLMClient]:
    def factory(model: str | None, vision: bool) -> LLMClient:
        default = settings.vision_model if vision else settings.extract_model
        return LLMClient(
            settings.llm_base_url,
            model or default,
            settings.llm_timeout,
            temperature=0,
            extra_body=settings.extract_extra_body,
            sync_transport=sync_transport,
        )

    return factory


def run_once(engine: Engine, settings: Settings, worker_id: str, sync_transport: httpx.BaseTransport | None = None) -> int | None:
    """Recover stale runs, then claim and execute one run. Returns its id, or None when the queue is empty."""
    recover_stale(engine)
    run_id = claim(engine, worker_id)
    if run_id is not None:
        status = execute(engine, run_id, UploadStore(engine, settings.uploads_dir), make_llm_factory(settings, sync_transport))
        log.info("run %s: %s", run_id, status)
    return run_id


def main() -> None:
    from .db import make_engine
    from .migrate import migrate

    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true", help="process the queue once, then exit")
    parser.add_argument("--poll", type=float, default=2.0, help="seconds between polls when idle")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    settings = Settings()
    engine = make_engine(settings.database_url)
    migrate(engine)
    worker_id = f"{socket.gethostname()}:{os.getpid()}"
    stopping = False

    def stop(*_: Any) -> None:
        nonlocal stopping
        stopping = True  # finish the current run, then exit (docker stop sends SIGTERM)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    log.info("worker %s started", worker_id)
    while not stopping:
        if run_once(engine, settings, worker_id) is None:
            if args.once:
                break
            time.sleep(args.poll)


if __name__ == "__main__":
    main()
