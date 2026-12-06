"""FMEA spreadsheet parser. Real sheets merge cells (asset repeated once over many rows): unmerge and fill first."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from openpyxl import load_workbook

COLUMNS = {
    "Asset": "asset_id",
    "Failure mode": "mode",
    "Severity": "severity",
    "Occurrence": "occurrence",
    "Detection": "detection",
    "Action": "action",
    "Action status": "action_status",
    "Due date": "action_due",
    "Owner": "action_owner",
}


def _fill_merged(ws) -> None:
    for merged in list(ws.merged_cells.ranges):
        value = ws.cell(row=merged.min_row, column=merged.min_col).value
        ws.unmerge_cells(str(merged))
        for r in range(merged.min_row, merged.max_row + 1):
            for c in range(merged.min_col, merged.max_col + 1):
                ws.cell(row=r, column=c).value = value


def read_fmea(path: Path) -> list[dict[str, Any]]:
    ws = load_workbook(path).active
    _fill_merged(ws)
    rows = ws.iter_rows(values_only=True)
    headers = [str(h).strip() if h is not None else "" for h in next(rows)]
    index = {COLUMNS[h]: i for i, h in enumerate(headers) if h in COLUMNS}
    missing = set(COLUMNS.values()) - set(index)
    if missing:
        raise ValueError(f"FMEA sheet is missing columns: {sorted(missing)}")
    records = []
    for values in rows:
        if not any(v is not None for v in values):
            continue
        rec = {name: values[i] for name, i in index.items()}
        if not rec["asset_id"] or not rec["mode"]:
            continue
        for key in ("severity", "occurrence", "detection"):
            rec[key] = int(rec[key]) if rec[key] is not None else None
        rec["rpn"] = rec["severity"] * rec["occurrence"] * rec["detection"] if None not in (rec["severity"], rec["occurrence"], rec["detection"]) else None
        if rec["action_due"] is not None:
            rec["action_due"] = str(rec["action_due"])[:10]
        records.append(rec)
    return records
