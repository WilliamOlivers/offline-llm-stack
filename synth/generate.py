"""Synthetic data in the same shape as real maintenance exports (including merged cells in the FMEA sheet).

Nothing here comes from a real system. Run with: python -m synth.generate --out data/synth
"""
from __future__ import annotations

import argparse
import csv
import random
from datetime import date, timedelta
from pathlib import Path

from openpyxl import Workbook

ASSET_NAMES = [
    "Compressor", "Conveyor", "Pump", "Furnace", "Press", "Cooling unit",
    "Test rig", "Packaging line", "Generator", "Mixer", "Crane", "Chiller",
]
SITES = ["Site North", "Site South"]
MODES = [
    "Bearing wear", "Seal leak", "Sensor drift", "Motor overheating", "Software fault",
    "Belt wear", "Lubricant degradation", "Power supply failure", "Valve sticking",
]
ACTIONS = [
    "Replace wearing parts", "Add vibration monitoring", "Recalibrate sensor", "Update firmware",
    "Review lubrication plan", "Add spare power supply", "Inspect seals", "Check alignment",
]
CATEGORIES = ["mechanical", "electrical", "software", "other"]
OWNERS = ["Team A", "Team B", "Team C"]
STATUSES = ["Open", "In progress", "Done"]
FMEA_HEADERS = ["Asset", "Asset name", "Failure mode", "Severity", "Occurrence", "Detection", "Action", "Action status", "Due date", "Owner"]


def generate(out_dir: Path, seed: int = 42) -> None:
    rng = random.Random(seed)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    assets = []
    for i, base in enumerate(ASSET_NAMES, start=1):
        assets.append(
            {
                "id": f"A-{i:03d}",
                "name": f"{base} {i:02d}",
                "site": rng.choice(SITES),
                "criticality": rng.randint(1, 5),
                "status": rng.choice(["in service", "in service", "in service", "degraded"]),
            }
        )
    with (out / "assets.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=["id", "name", "site", "criticality", "status"])
        writer.writeheader()
        writer.writerows(assets)

    wb = Workbook()
    ws = wb.active
    ws.title = "FMEA"
    ws.append(FMEA_HEADERS)
    row = 2
    for asset in assets:
        start = row
        for mode in rng.sample(MODES, rng.randint(3, 5)):
            has_action = rng.random() < 0.8
            due = date(2025, 1, 1) + timedelta(days=rng.randint(0, 900))
            ws.append(
                [
                    asset["id"], asset["name"], mode,
                    rng.randint(1, 10), rng.randint(1, 10), rng.randint(1, 10),
                    rng.choice(ACTIONS) if has_action else None,
                    rng.choice(STATUSES) if has_action else None,
                    due.isoformat() if has_action else None,
                    rng.choice(OWNERS) if has_action else None,
                ]
            )
            row += 1
        if row - start > 1:  # real sheets merge the asset columns over its rows
            ws.merge_cells(start_row=start, end_row=row - 1, start_column=1, end_column=1)
            ws.merge_cells(start_row=start, end_row=row - 1, start_column=2, end_column=2)
    wb.save(out / "fmea.xlsx")

    with (out / "incidents.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["id", "asset_id", "date", "category", "description", "downtime_h"])
        incident_id = 1
        for asset in assets:
            for _ in range(rng.randint(20, 60)):
                day = date(2021, 1, 1) + timedelta(days=rng.randint(0, 1800))
                category = rng.choice(CATEGORIES)
                writer.writerow(
                    [incident_id, asset["id"], day.isoformat(), category, f"{category} incident: {rng.choice(MODES).lower()}", round(rng.uniform(0.5, 48), 1)]
                )
                incident_id += 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="data/synth")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    generate(Path(args.out), args.seed)
    print(f"synthetic data written to {args.out}")
