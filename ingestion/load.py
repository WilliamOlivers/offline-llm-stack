"""Load CSV/XLSX exports into the database. Idempotent: tables are emptied before loading.

Usage: python -m ingestion.load --data data/synth --db sqlite:///data/app.db
"""
from __future__ import annotations

import argparse
import csv
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import Engine

from back.db import make_engine

from .parse_fmea import read_fmea

SCHEMA = Path(__file__).with_name("schema.sql")


def init_db(engine: Engine) -> None:
    statements = [s.strip() for s in SCHEMA.read_text(encoding="utf-8").split(";") if s.strip()]
    with engine.begin() as conn:
        for statement in statements:
            conn.execute(text(statement))


def load_all(engine: Engine, data_dir: Path) -> dict[str, int]:
    data_dir = Path(data_dir)
    with (data_dir / "assets.csv").open(encoding="utf-8", newline="") as fh:
        assets = [{**r, "criticality": int(r["criticality"])} for r in csv.DictReader(fh)]
    with (data_dir / "incidents.csv").open(encoding="utf-8", newline="") as fh:
        incidents = [{**r, "id": int(r["id"]), "downtime_h": float(r["downtime_h"])} for r in csv.DictReader(fh)]
    modes = read_fmea(data_dir / "fmea.xlsx")
    for i, m in enumerate(modes, start=1):
        m["id"] = i
    with engine.begin() as conn:
        for table in ("incidents", "failure_modes", "assets"):
            conn.execute(text(f"DELETE FROM {table}"))
        conn.execute(text("INSERT INTO assets (id, name, site, criticality, status) VALUES (:id, :name, :site, :criticality, :status)"), assets)
        conn.execute(
            text(
                "INSERT INTO failure_modes (id, asset_id, mode, severity, occurrence, detection, rpn, action, action_status, action_due, action_owner) "
                "VALUES (:id, :asset_id, :mode, :severity, :occurrence, :detection, :rpn, :action, :action_status, :action_due, :action_owner)"
            ),
            modes,
        )
        conn.execute(
            text("INSERT INTO incidents (id, asset_id, date, category, description, downtime_h) VALUES (:id, :asset_id, :date, :category, :description, :downtime_h)"),
            incidents,
        )
    return {"assets": len(assets), "failure_modes": len(modes), "incidents": len(incidents)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", default="data/synth")
    parser.add_argument("--db", default="sqlite:///data/app.db")
    args = parser.parse_args()
    if args.db.startswith("sqlite:///"):
        Path(args.db.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
    engine = make_engine(args.db)
    init_db(engine)
    print(load_all(engine, Path(args.data)))
