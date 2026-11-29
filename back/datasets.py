"""Datasets: named groups of business rows that can be shown to or hidden from the model, or deleted as a unit.

All writes to business tables go through a dataset (replace_rows), so every row has a provenance.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

TABLES = ("assets", "failure_modes", "incidents")
INSERT_COLUMNS = {
    "assets": ("id", "name", "site", "criticality", "status"),
    "failure_modes": ("asset_id", "mode", "severity", "occurrence", "detection", "rpn", "action", "action_status", "action_due", "action_owner"),
    "incidents": ("asset_id", "date", "category", "description", "downtime_h"),
}


class DatasetError(ValueError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _counts(conn: Connection, dataset_id: int) -> dict[str, int]:
    return {t: conn.execute(text(f"SELECT COUNT(*) FROM {t} WHERE dataset_id = :id"), {"id": dataset_id}).scalar_one() for t in TABLES}


def _row(conn: Connection, dataset_id: int) -> dict[str, Any] | None:
    row = conn.execute(text("SELECT * FROM datasets WHERE id = :id"), {"id": dataset_id}).mappings().first()
    if row is None:
        return None
    return {**dict(row), "enabled": bool(row["enabled"]), "counts": _counts(conn, dataset_id)}


def list_datasets(engine: Engine) -> list[dict[str, Any]]:
    with engine.connect() as conn:
        ids = conn.execute(text("SELECT id FROM datasets ORDER BY id")).scalars().all()
        return [_row(conn, i) for i in ids]


def get(engine: Engine, dataset_id: int) -> dict[str, Any] | None:
    with engine.connect() as conn:
        return _row(conn, dataset_id)


def get_or_create(conn: Connection, name: str, source: str | None = None) -> int:
    found = conn.execute(text("SELECT id FROM datasets WHERE name = :n"), {"n": name}).scalar()
    if found is not None:
        return found
    now = _now()
    conn.execute(
        text("INSERT INTO datasets (name, source, enabled, created_at, updated_at) VALUES (:n, :s, 1, :c, :c)"),
        {"n": name, "s": source, "c": now},
    )
    return conn.execute(text("SELECT id FROM datasets WHERE name = :n"), {"n": name}).scalar_one()


def set_enabled(engine: Engine, dataset_id: int, enabled: bool) -> dict[str, Any] | None:
    with engine.begin() as conn:
        done = conn.execute(
            text("UPDATE datasets SET enabled = :e, updated_at = :u WHERE id = :id"),
            {"e": 1 if enabled else 0, "u": _now(), "id": dataset_id},
        )
        return _row(conn, dataset_id) if done.rowcount else None


def delete(engine: Engine, dataset_id: int) -> dict[str, int] | None:
    """Delete a dataset and all its rows, atomically. Returns the number of rows removed per table."""
    with engine.begin() as conn:
        if conn.execute(text("SELECT id FROM datasets WHERE id = :id"), {"id": dataset_id}).scalar() is None:
            return None
        counts = _counts(conn, dataset_id)
        for table in TABLES:
            conn.execute(text(f"DELETE FROM {table} WHERE dataset_id = :id"), {"id": dataset_id})
        conn.execute(text("DELETE FROM datasets WHERE id = :id"), {"id": dataset_id})
        return counts


def replace_rows(conn: Connection, dataset_id: int, rows: dict[str, list[dict[str, Any]]]) -> dict[str, int]:
    """Replace the dataset's rows in the given tables (in the caller's transaction).

    Asset ids are global: an asset already owned by another dataset is refused rather than overwritten.
    """
    assets = rows.get("assets", [])
    if assets:
        ids = [a["id"] for a in assets]
        if len(set(ids)) != len(ids):
            raise DatasetError("identifiants de moyen en double dans les données")
        taken = sorted(
            {
                r[0]
                for chunk in (ids[i : i + 500] for i in range(0, len(ids), 500))
                for r in conn.execute(
                    text(f"SELECT id FROM assets WHERE dataset_id <> :d AND id IN ({','.join(f':i{n}' for n in range(len(chunk)))})"),
                    {"d": dataset_id, **{f"i{n}": v for n, v in enumerate(chunk)}},
                )
            }
        )
        if taken:
            raise DatasetError(f"moyens déjà présents dans un autre dataset : {', '.join(taken[:10])}" + (" …" if len(taken) > 10 else ""))
    for table in reversed(TABLES):  # children first
        if table in rows:
            conn.execute(text(f"DELETE FROM {table} WHERE dataset_id = :d"), {"d": dataset_id})
    counts = {}
    for table in TABLES:
        if table not in rows:
            continue
        cols = INSERT_COLUMNS[table]
        data = [{**{c: r.get(c) for c in cols}, "dataset_id": dataset_id} for r in rows[table]]
        if data:
            conn.execute(
                text(f"INSERT INTO {table} ({', '.join(cols)}, dataset_id) VALUES ({', '.join(':' + c for c in cols)}, :dataset_id)"),
                data,
            )
        counts[table] = len(data)
    conn.execute(text("UPDATE datasets SET updated_at = :u WHERE id = :d"), {"u": _now(), "d": dataset_id})
    return counts
