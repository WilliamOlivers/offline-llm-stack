-- Portable between SQLite and PostgreSQL. Dates are ISO text (YYYY-MM-DD) so comparisons behave the same on both.
CREATE TABLE IF NOT EXISTS assets (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    site TEXT,
    criticality INTEGER,
    status TEXT
);
CREATE TABLE IF NOT EXISTS failure_modes (
    id INTEGER PRIMARY KEY,
    asset_id TEXT NOT NULL,
    mode TEXT,
    severity INTEGER,
    occurrence INTEGER,
    detection INTEGER,
    rpn INTEGER,
    action TEXT,
    action_status TEXT,
    action_due TEXT,
    action_owner TEXT
);
CREATE TABLE IF NOT EXISTS incidents (
    id INTEGER PRIMARY KEY,
    asset_id TEXT NOT NULL,
    date TEXT,
    category TEXT,
    description TEXT,
    downtime_h REAL
);
CREATE INDEX IF NOT EXISTS idx_incidents_asset ON incidents (asset_id, date);
CREATE INDEX IF NOT EXISTS idx_failure_modes_asset ON failure_modes (asset_id);
