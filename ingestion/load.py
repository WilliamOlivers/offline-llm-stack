"""Load CSV/XLSX exports into a dataset. Idempotent: the dataset's rows are replaced, other datasets are untouched.

Usage: python -m ingestion.load --data data/synth --db sqlite:///data/app.db [--dataset "Données initiales"]
"""
from __future__ import annotations

import argparse
import csv
from pathlib import Path

from sqlalchemy.engine import Engine

from back import datasets
from back.db import make_engine
from back.migrate import migrate

from .parse_fmea import read_fmea

DEFAULT_DATASET = "Données initiales"


def init_db(engine: Engine) -> None:
    """Create or upgrade the schema (kept for existing callers; see back/migrate.py)."""
    migrate(engine)


def load_all(engine: Engine, data_dir: Path, dataset: str = DEFAULT_DATASET) -> dict[str, int]:
    data_dir = Path(data_dir)
    with (data_dir / "assets.csv").open(encoding="utf-8", newline="") as fh:
        assets = [{**r, "criticality": int(r["criticality"])} for r in csv.DictReader(fh)]
    with (data_dir / "incidents.csv").open(encoding="utf-8", newline="") as fh:
        incidents = [{**r, "downtime_h": float(r["downtime_h"])} for r in csv.DictReader(fh)]
    modes = read_fmea(data_dir / "fmea.xlsx")
    with engine.begin() as conn:
        dataset_id = datasets.get_or_create(conn, dataset, source=f"fichiers {data_dir}")
        counts = datasets.replace_rows(conn, dataset_id, {"assets": assets, "failure_modes": modes, "incidents": incidents})
    return {**counts, "dataset_id": dataset_id}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", default="data/synth")
    parser.add_argument("--db", default="sqlite:///data/app.db")
    parser.add_argument("--dataset", default=DEFAULT_DATASET)
    args = parser.parse_args()
    if args.db.startswith("sqlite:///"):
        Path(args.db.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
    engine = make_engine(args.db)
    init_db(engine)
    print(load_all(engine, Path(args.data), args.dataset))
