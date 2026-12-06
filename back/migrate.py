"""Schema migrations: numbered SQL files in back/migrations, each applied once, in order.

- NNNN_name.sql runs on every database; NNNN_name.<dialect>.sql (sqlite, postgresql) only on that one,
  right after the common file of the same number.
- Applied versions are recorded in schema_version. Never edit an applied file: add a new number.
- Statements are split on ';' (so no ';' inside string literals) and sent as-is (no bind parameters).
- Everything runs in one transaction; on PostgreSQL an advisory lock serialises concurrent start-ups.

Usage: python -m back.migrate --db sqlite:///data/app.db
"""
from __future__ import annotations

import argparse
import re
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy.engine import Engine

MIGRATIONS = Path(__file__).with_name("migrations")
FILENAME = re.compile(r"^(\d{4})_[a-z0-9_]+(?:\.(sqlite|postgresql))?\.sql$")
LOCK_ID = 724_001


def _files(dialect: str) -> dict[int, list[Path]]:
    found: dict[int, list[tuple[bool, Path]]] = {}
    for path in MIGRATIONS.glob("*.sql"):
        m = FILENAME.match(path.name)
        if not m:
            raise ValueError(f"bad migration file name: {path.name}")
        if m.group(2) and m.group(2) != dialect:
            continue
        found.setdefault(int(m.group(1)), []).append((bool(m.group(2)), path))
    return {v: [p for _, p in sorted(items)] for v, items in found.items()}  # common file first


def _statements(sql: str) -> list[str]:
    lines = [line for line in sql.splitlines() if not line.strip().startswith("--")]
    return [s.strip() for s in "\n".join(lines).split(";") if s.strip()]


def migrate(engine: Engine) -> list[int]:
    """Apply pending migrations; return the versions applied (empty when up to date)."""
    dialect = engine.dialect.name
    files = _files(dialect)
    applied: list[int] = []
    with engine.begin() as conn:
        if dialect == "postgresql":
            conn.exec_driver_sql(f"SELECT pg_advisory_xact_lock({LOCK_ID})")
        conn.exec_driver_sql("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
        done = {row[0] for row in conn.exec_driver_sql("SELECT version FROM schema_version")}
        for version in sorted(files):
            if version in done:
                continue
            for path in files[version]:
                for statement in _statements(path.read_text(encoding="utf-8")):
                    conn.exec_driver_sql(statement)
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            conn.exec_driver_sql(f"INSERT INTO schema_version (version, applied_at) VALUES ({version}, '{now}')")
            applied.append(version)
    return applied


if __name__ == "__main__":
    from .db import make_engine

    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="sqlite:///data/app.db")
    args = parser.parse_args()
    print({"applied": migrate(make_engine(args.db))})
