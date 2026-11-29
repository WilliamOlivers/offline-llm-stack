-- Datasets: every business row belongs to one. Only rows of enabled datasets are visible to the model,
-- through the visible_* views (the tools never read the base tables).
-- Existing rows go to dataset 1. No foreign key on dataset_id: SQLite cannot add one with a default to an
-- existing table; deleting a dataset removes its rows in the same transaction instead (back/datasets.py).
CREATE TABLE datasets (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    source TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
INSERT INTO datasets (id, name, source, enabled, created_at, updated_at)
VALUES (1, 'Données initiales', 'données présentes avant les datasets', 1, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP);

ALTER TABLE assets ADD COLUMN dataset_id INTEGER NOT NULL DEFAULT 1;
ALTER TABLE failure_modes ADD COLUMN dataset_id INTEGER NOT NULL DEFAULT 1;
ALTER TABLE incidents ADD COLUMN dataset_id INTEGER NOT NULL DEFAULT 1;
CREATE INDEX idx_assets_dataset ON assets (dataset_id);
CREATE INDEX idx_failure_modes_dataset ON failure_modes (dataset_id);
CREATE INDEX idx_incidents_dataset ON incidents (dataset_id);

CREATE VIEW visible_assets AS
    SELECT t.* FROM assets t JOIN datasets d ON d.id = t.dataset_id WHERE d.enabled = 1;
CREATE VIEW visible_failure_modes AS
    SELECT t.* FROM failure_modes t JOIN datasets d ON d.id = t.dataset_id WHERE d.enabled = 1;
CREATE VIEW visible_incidents AS
    SELECT t.* FROM incidents t JOIN datasets d ON d.id = t.dataset_id WHERE d.enabled = 1;
