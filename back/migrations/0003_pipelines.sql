-- Ingestion pipelines (M1): uploaded files, versioned pipeline graphs, runs (= jobs), per-node results,
-- and staging rows awaiting human review. JSON is stored as TEXT (portable).
CREATE TABLE uploads (
    id TEXT PRIMARY KEY,
    filename TEXT NOT NULL,
    media_type TEXT NOT NULL,
    kind TEXT NOT NULL,
    size INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE pipelines (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    current_version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE pipeline_versions (
    pipeline_id INTEGER NOT NULL,
    version INTEGER NOT NULL,
    graph TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (pipeline_id, version)
);

-- status: queued, running, succeeded, failed
CREATE TABLE runs (
    id INTEGER PRIMARY KEY,
    pipeline_id INTEGER NOT NULL,
    version INTEGER NOT NULL,
    upload_id TEXT NOT NULL,
    status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    worker TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    heartbeat_at TEXT,
    finished_at TEXT
);
CREATE INDEX idx_runs_status ON runs (status, id);
CREATE INDEX idx_runs_pipeline ON runs (pipeline_id, id);

-- status: pending, running, ok, error, skipped
CREATE TABLE node_runs (
    run_id INTEGER NOT NULL,
    node_id TEXT NOT NULL,
    status TEXT NOT NULL,
    preview TEXT,
    error TEXT,
    started_at TEXT,
    finished_at TEXT,
    PRIMARY KEY (run_id, node_id)
);

-- status: pending, approved, rejected (review is M3)
CREATE TABLE staging_rows (
    id INTEGER PRIMARY KEY,
    run_id INTEGER NOT NULL,
    target TEXT NOT NULL,
    row_index INTEGER NOT NULL,
    data TEXT NOT NULL,
    errors TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    provenance TEXT NOT NULL,
    created_at TEXT NOT NULL,
    reviewed_at TEXT,
    reviewed_by TEXT
);
CREATE INDEX idx_staging_run ON staging_rows (run_id, status);
