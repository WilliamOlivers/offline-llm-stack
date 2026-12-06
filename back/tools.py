"""Tools the model can call. Read-only on the data; exports only write to the file store.

Design rule: figures, dates and statuses come from these functions (SQL), never from the model.
The tools read the visible_* views only, i.e. rows of enabled datasets (see back/datasets.py).
Adding a tool = adding one decorated function here.
"""
from __future__ import annotations

import io
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Callable

from sqlalchemy.engine import Engine

from .db import query
from .files import FileStore

ASSET_ID = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
MAX_ROWS = 50
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


@dataclass
class ToolContext:
    engine: Engine
    files: FileStore
    today: date | None = None  # injectable for tests

    def now(self) -> date:
        return self.today or date.today()


REGISTRY: dict[str, dict[str, Any]] = {}


def tool(name: str, description: str, properties: dict, required: list[str]) -> Callable:
    def decorator(fn: Callable) -> Callable:
        REGISTRY[name] = {
            "fn": fn,
            "schema": {
                "type": "function",
                "function": {
                    "name": name,
                    "description": description,
                    "parameters": {"type": "object", "properties": properties, "required": required},
                },
            },
        }
        return fn

    return decorator


def schemas() -> list[dict[str, Any]]:
    return [entry["schema"] for entry in REGISTRY.values()]


def execute(ctx: ToolContext, name: str, args: Any) -> dict[str, Any]:
    entry = REGISTRY.get(name)
    if entry is None:
        return {"error": "unknown_tool", "tool": name}
    if not isinstance(args, dict):
        return {"error": "invalid_arguments"}
    try:
        return entry["fn"](ctx, **args)
    except TypeError as exc:
        return {"error": "invalid_arguments", "detail": str(exc)}


def _asset(ctx: ToolContext, asset_id: Any) -> dict | None:
    if not isinstance(asset_id, str) or not ASSET_ID.match(asset_id):
        return None
    rows = query(ctx.engine, "SELECT id, name, site, criticality, status FROM visible_assets WHERE id = :id", id=asset_id)
    return rows[0] if rows else None


def _not_found(asset_id: Any) -> dict[str, Any]:
    return {"error": "asset_not_found", "asset_id": asset_id}


_ASSET_PROP = {"asset_id": {"type": "string", "description": "Asset identifier, e.g. A-001"}}


@tool("get_asset_status", "Statut d'un moyen : criticité, actions ouvertes ou en retard, incidents des 12 derniers mois.", _ASSET_PROP, ["asset_id"])
def get_asset_status(ctx: ToolContext, asset_id: str) -> dict[str, Any]:
    asset = _asset(ctx, asset_id)
    if asset is None:
        return _not_found(asset_id)
    today = ctx.now().isoformat()
    since = (ctx.now() - timedelta(days=365)).isoformat()
    actions = query(
        ctx.engine,
        "SELECT action, action_status, action_due, action_owner FROM visible_failure_modes "
        "WHERE asset_id = :id AND action IS NOT NULL AND action_status <> 'Done'",
        id=asset_id,
    )
    overdue = [a for a in actions if a["action_due"] and a["action_due"] < today]
    incidents = query(
        ctx.engine,
        "SELECT date, category, description, downtime_h FROM visible_incidents "
        "WHERE asset_id = :id AND date >= :since ORDER BY date DESC",
        id=asset_id,
        since=since,
    )
    last = query(
        ctx.engine,
        "SELECT date, category, description, downtime_h FROM visible_incidents WHERE asset_id = :id ORDER BY date DESC LIMIT 1",
        id=asset_id,
    )
    return {
        "as_of": today,
        "asset": asset,
        "open_actions": len(actions),
        "overdue_actions": len(overdue),
        "incidents_12m": len(incidents),
        "downtime_h_12m": round(sum(i["downtime_h"] or 0 for i in incidents), 1),
        "last_incident": last[0] if last else None,
        "source": "tables assets, failure_modes, incidents",
    }


@tool(
    "list_open_actions",
    "Liste les actions ouvertes (ou seulement en retard), pour un moyen ou pour tous.",
    {
        "asset_id": {"type": "string", "description": "Optional asset identifier"},
        "overdue_only": {"type": "boolean", "description": "Only actions past their due date"},
    },
    [],
)
def list_open_actions(ctx: ToolContext, asset_id: str | None = None, overdue_only: bool = False) -> dict[str, Any]:
    sql = (
        "SELECT asset_id, mode, action, action_status, action_due, action_owner FROM visible_failure_modes "
        "WHERE action IS NOT NULL AND action_status <> 'Done'"
    )
    params: dict[str, Any] = {}
    if asset_id:
        if _asset(ctx, asset_id) is None:
            return _not_found(asset_id)
        sql += " AND asset_id = :id"
        params["id"] = asset_id
    sql += " ORDER BY action_due, asset_id"
    rows = query(ctx.engine, sql, **params)
    today = ctx.now().isoformat()
    if overdue_only:
        rows = [r for r in rows if r["action_due"] and r["action_due"] < today]
    return {
        "as_of": today,
        "count": len(rows),
        "actions": rows[:MAX_ROWS],
        "truncated": len(rows) > MAX_ROWS,
        "source": "table failure_modes",
    }


@tool(
    "get_incident_history",
    "Historique des incidents d'un moyen, éventuellement à partir d'une année.",
    {**_ASSET_PROP, "since_year": {"type": "integer", "description": "First year to include"}, "limit": {"type": "integer"}},
    ["asset_id"],
)
def get_incident_history(ctx: ToolContext, asset_id: str, since_year: int | None = None, limit: int = MAX_ROWS) -> dict[str, Any]:
    if _asset(ctx, asset_id) is None:
        return _not_found(asset_id)
    limit = max(1, min(int(limit), MAX_ROWS))
    since = f"{int(since_year):04d}-01-01" if since_year else "0000-01-01"
    rows = query(
        ctx.engine,
        "SELECT date, category, description, downtime_h FROM visible_incidents "
        "WHERE asset_id = :id AND date >= :since ORDER BY date DESC",
        id=asset_id,
        since=since,
    )
    return {
        "asset_id": asset_id,
        "count": len(rows),
        "incidents": rows[:limit],
        "truncated": len(rows) > limit,
        "source": "table incidents",
    }


def _all_incidents(ctx: ToolContext, asset_id: str) -> list[dict[str, Any]]:
    return query(
        ctx.engine,
        "SELECT date, category, description, downtime_h FROM visible_incidents WHERE asset_id = :id ORDER BY date",
        id=asset_id,
    )


@tool("export_history_xlsx", "Exporte l'historique complet des incidents d'un moyen dans un fichier Excel.", _ASSET_PROP, ["asset_id"])
def export_history_xlsx(ctx: ToolContext, asset_id: str) -> dict[str, Any]:
    from openpyxl import Workbook

    if _asset(ctx, asset_id) is None:
        return _not_found(asset_id)
    wb = Workbook()
    ws = wb.active
    ws.title = "History"
    ws.append(["Date", "Category", "Description", "Downtime (h)"])
    for row in _all_incidents(ctx, asset_id):
        ws.append([row["date"], row["category"], row["description"], row["downtime_h"]])
    buffer = io.BytesIO()
    wb.save(buffer)
    return {**ctx.files.save(buffer.getvalue(), f"history_{asset_id}.xlsx", XLSX), "source": "table incidents"}


@tool("export_health_sheet_docx", "Génère la fiche santé d'un moyen au format Word.", _ASSET_PROP, ["asset_id"])
def export_health_sheet_docx(ctx: ToolContext, asset_id: str) -> dict[str, Any]:
    from docx import Document

    asset = _asset(ctx, asset_id)
    if asset is None:
        return _not_found(asset_id)
    modes = query(
        ctx.engine,
        "SELECT mode, severity, occurrence, detection, rpn, action, action_status, action_due, action_owner "
        "FROM visible_failure_modes WHERE asset_id = :id ORDER BY rpn DESC",
        id=asset_id,
    )
    incidents = _all_incidents(ctx, asset_id)
    doc = Document()
    doc.add_heading(f"Health sheet - {asset['name']} ({asset['id']})", level=1)
    doc.add_paragraph(f"Site: {asset['site']}    Criticality: {asset['criticality']}    Status: {asset['status']}")
    doc.add_paragraph(f"Generated on {ctx.now().isoformat()} from tables assets, failure_modes, incidents.")
    doc.add_heading("Failure modes", level=2)
    table = doc.add_table(rows=1, cols=6)
    table.style = "Table Grid"
    for cell, title in zip(table.rows[0].cells, ["Mode", "S", "O", "D", "RPN", "Action (status, due)"]):
        cell.text = title
    for m in modes:
        cells = table.add_row().cells
        cells[0].text = str(m["mode"])
        cells[1].text = str(m["severity"])
        cells[2].text = str(m["occurrence"])
        cells[3].text = str(m["detection"])
        cells[4].text = str(m["rpn"])
        cells[5].text = f"{m['action'] or '-'} ({m['action_status'] or '-'}, {m['action_due'] or '-'})"
    doc.add_heading("Incidents by category", level=2)
    by_cat = Counter(i["category"] for i in incidents)
    for cat, n in sorted(by_cat.items()):
        hours = sum(i["downtime_h"] or 0 for i in incidents if i["category"] == cat)
        doc.add_paragraph(f"{cat}: {n} incidents, {hours:.1f} h downtime", style="List Bullet")
    buffer = io.BytesIO()
    doc.save(buffer)
    return {**ctx.files.save(buffer.getvalue(), f"health_sheet_{asset_id}.docx", DOCX), "source": "tables assets, failure_modes, incidents"}


@tool("plot_downtime_png", "Trace les heures d'arrêt par année d'un moyen (graphique PNG).", _ASSET_PROP, ["asset_id"])
def plot_downtime_png(ctx: ToolContext, asset_id: str) -> dict[str, Any]:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    if _asset(ctx, asset_id) is None:
        return _not_found(asset_id)
    per_year: Counter = Counter()
    for i in _all_incidents(ctx, asset_id):
        per_year[str(i["date"])[:4]] += i["downtime_h"] or 0
    years = sorted(per_year)
    fig, ax = plt.subplots(figsize=(6, 3.2))
    ax.bar(years, [per_year[y] for y in years])
    ax.set_title(f"Downtime per year - {asset_id}")
    ax.set_ylabel("hours")
    fig.tight_layout()
    buffer = io.BytesIO()
    fig.savefig(buffer, format="png", dpi=120)
    plt.close(fig)
    return {**ctx.files.save(buffer.getvalue(), f"downtime_{asset_id}.png", "image/png"), "source": "table incidents"}
