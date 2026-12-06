"""Pipelines: a graph of nodes saved as immutable versions, and runs (one file through one version).

Graph format (stored as JSON):
    {"nodes": [{"id": "src", "type": "file_source", "config": {...}, "position": {"x": 0, "y": 0}}, ...],
     "edges": [{"from": "src", "to": "extract"}, ...]}
Rules (M1): exactly one source node; every other node has exactly one input; no cycles. Fan-out is allowed.
"position" and other UI-only fields are kept as-is and ignored by the engine.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.engine import Engine

from .nodes import REGISTRY

NODE_ID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
MAX_NODES = 50


class GraphError(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


class Conflict(ValueError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def order(graph: dict[str, Any]) -> list[str]:
    """Node ids in execution order (inputs first); raises GraphError on a cycle."""
    ids = [n["id"] for n in graph["nodes"]]
    incoming = {i: 0 for i in ids}
    children: dict[str, list[str]] = {i: [] for i in ids}
    for e in graph["edges"]:
        incoming[e["to"]] += 1
        children[e["from"]].append(e["to"])
    ready = [i for i in ids if incoming[i] == 0]
    out = []
    while ready:
        current = ready.pop(0)
        out.append(current)
        for child in children[current]:
            incoming[child] -= 1
            if incoming[child] == 0:
                ready.append(child)
    if len(out) != len(ids):
        raise GraphError(["le graphe contient une boucle"])
    return out


def parent_of(graph: dict[str, Any], node_id: str) -> str | None:
    return next((e["from"] for e in graph["edges"] if e["to"] == node_id), None)


def validate_graph(graph: Any) -> dict[str, Any]:
    """Check structure, node types and configs. Returns the graph with configs normalised (defaults filled)."""
    if not isinstance(graph, dict) or not isinstance(graph.get("nodes"), list) or not isinstance(graph.get("edges", []), list):
        raise GraphError(["graphe invalide : attendu {\"nodes\": [...], \"edges\": [...]}"])
    nodes, edges = graph["nodes"], graph.get("edges", [])
    errors: list[str] = []
    if not 1 <= len(nodes) <= MAX_NODES:
        raise GraphError([f"entre 1 et {MAX_NODES} nœuds"])
    by_id: dict[str, dict[str, Any]] = {}
    clean_nodes = []
    for n in nodes:
        nid = n.get("id") if isinstance(n, dict) else None
        if not isinstance(nid, str) or not NODE_ID.match(nid):
            errors.append(f"identifiant de nœud invalide : {nid!r}")
            continue
        if nid in by_id:
            errors.append(f"nœud en double : {nid}")
            continue
        node_type = REGISTRY.get(n.get("type"))
        if node_type is None:
            errors.append(f"{nid} : type inconnu {n.get('type')!r}")
            continue
        try:
            config = node_type.config.model_validate(n.get("config") or {}).model_dump()
        except ValidationError as exc:
            errors += [f"{nid} : {'.'.join(map(str, e['loc'])) or 'config'} : {e['msg']}" for e in exc.errors()]
            continue
        clean = {**n, "config": config}
        by_id[nid] = clean
        clean_nodes.append(clean)
    clean_edges = []
    inputs: dict[str, int] = {}
    for e in edges:
        src, dst = (e.get("from"), e.get("to")) if isinstance(e, dict) else (None, None)
        if src not in by_id or dst not in by_id:
            errors.append(f"lien vers un nœud inconnu : {src!r} -> {dst!r}")
            continue
        if src == dst:
            errors.append(f"lien d'un nœud vers lui-même : {src}")
            continue
        inputs[dst] = inputs.get(dst, 0) + 1
        clean_edges.append({"from": src, "to": dst})
        produced, accepted = set(REGISTRY[by_id[src]["type"]].produces), set(REGISTRY[by_id[dst]["type"]].accepts)
        if accepted and not produced & accepted:
            errors.append(f"{src} -> {dst} : {by_id[dst]['type']} attend {'/'.join(sorted(accepted))}, reçoit {'/'.join(sorted(produced))}")
    if errors:
        raise GraphError(errors)
    sources = [nid for nid, n in by_id.items() if not REGISTRY[n["type"]].accepts]
    if len(sources) != 1:
        errors.append("il faut exactement un nœud Fichier")
    for nid, n in by_id.items():
        expected = 0 if not REGISTRY[n["type"]].accepts else 1
        if inputs.get(nid, 0) != expected:
            errors.append(f"{nid} : {'aucune entrée attendue' if expected == 0 else 'une entrée attendue'}, {inputs.get(nid, 0)} reçue(s)")
    if errors:
        raise GraphError(errors)
    result = {**graph, "nodes": clean_nodes, "edges": clean_edges}
    order(result)  # cycle check
    _check_targets(result)
    return result


def _check_targets(graph: dict[str, Any]) -> None:
    """An extraction feeding a staging node must aim at the same table (otherwise every row would be invalid)."""
    by_id = {n["id"]: n for n in graph["nodes"]}
    errors = []
    for n in graph["nodes"]:
        if n["type"] != "to_staging":
            continue
        current = parent_of(graph, n["id"])
        while current:
            up = by_id[current]
            if "target" in up["config"] and up["type"] != "to_staging" and up["config"]["target"] != n["config"]["target"]:
                errors.append(f"{n['id']} : table {n['config']['target']} mais {current} extrait pour {up['config']['target']}")
            current = parent_of(graph, current)
    if errors:
        raise GraphError(errors)


# ---------- Storage ----------

def _pipeline(conn, pipeline_id: int, version: int | None = None) -> dict[str, Any] | None:
    p = conn.execute(text("SELECT * FROM pipelines WHERE id = :id"), {"id": pipeline_id}).mappings().first()
    if p is None:
        return None
    v = version or p["current_version"]
    row = conn.execute(text("SELECT graph FROM pipeline_versions WHERE pipeline_id = :id AND version = :v"), {"id": pipeline_id, "v": v}).first()
    if row is None:
        return None
    return {**dict(p), "version": v, "graph": json.loads(row[0])}


def create(engine: Engine, name: str, graph: Any) -> dict[str, Any]:
    clean = validate_graph(graph)
    name = name.strip()
    if not name:
        raise GraphError(["nom obligatoire"])
    now = _now()
    with engine.begin() as conn:
        if conn.execute(text("SELECT id FROM pipelines WHERE name = :n"), {"n": name}).scalar() is not None:
            raise Conflict(f"un pipeline « {name} » existe déjà")
        conn.execute(text("INSERT INTO pipelines (name, current_version, created_at, updated_at) VALUES (:n, 1, :t, :t)"), {"n": name, "t": now})
        pid = conn.execute(text("SELECT id FROM pipelines WHERE name = :n"), {"n": name}).scalar_one()
        conn.execute(
            text("INSERT INTO pipeline_versions (pipeline_id, version, graph, created_at) VALUES (:p, 1, :g, :t)"),
            {"p": pid, "g": json.dumps(clean, ensure_ascii=False), "t": now},
        )
        return _pipeline(conn, pid)


def save_version(engine: Engine, pipeline_id: int, graph: Any) -> dict[str, Any] | None:
    """Store a new version (versions are immutable, so past runs stay reproducible). Unchanged graph = no new version."""
    clean = validate_graph(graph)
    with engine.begin() as conn:
        current = _pipeline(conn, pipeline_id)
        if current is None:
            return None
        if current["graph"] == clean:
            return current
        version = current["current_version"] + 1
        now = _now()
        conn.execute(
            text("INSERT INTO pipeline_versions (pipeline_id, version, graph, created_at) VALUES (:p, :v, :g, :t)"),
            {"p": pipeline_id, "v": version, "g": json.dumps(clean, ensure_ascii=False), "t": now},
        )
        conn.execute(text("UPDATE pipelines SET current_version = :v, updated_at = :t WHERE id = :p"), {"v": version, "t": now, "p": pipeline_id})
        return _pipeline(conn, pipeline_id)


def get(engine: Engine, pipeline_id: int, version: int | None = None) -> dict[str, Any] | None:
    with engine.connect() as conn:
        return _pipeline(conn, pipeline_id, version)


def list_pipelines(engine: Engine) -> list[dict[str, Any]]:
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(text("SELECT * FROM pipelines ORDER BY name")).mappings()]


# ---------- Runs ----------

def enqueue(engine: Engine, pipeline_id: int, upload_id: str, force: bool = False) -> tuple[dict[str, Any], bool]:
    """Queue a run of the current version on a file. Returns (run, reused): the same file through the same
    version is not processed twice unless force=True (or the earlier run failed)."""
    with engine.begin() as conn:
        p = conn.execute(text("SELECT current_version FROM pipelines WHERE id = :id"), {"id": pipeline_id}).first()
        if p is None:
            raise LookupError("pipeline not found")
        if conn.execute(text("SELECT id FROM uploads WHERE id = :u"), {"u": upload_id}).scalar() is None:
            raise LookupError("upload not found")
        if not force:
            existing = conn.execute(
                text(
                    "SELECT id FROM runs WHERE pipeline_id = :p AND version = :v AND upload_id = :u "
                    "AND status IN ('queued', 'running', 'succeeded') ORDER BY id DESC LIMIT 1"
                ),
                {"p": pipeline_id, "v": p[0], "u": upload_id},
            ).scalar()
            if existing is not None:
                return get_run(engine, existing, conn=conn), True
        run_id = conn.execute(
            text("INSERT INTO runs (pipeline_id, version, upload_id, status, attempts, created_at) VALUES (:p, :v, :u, 'queued', 0, :t) RETURNING id"),
            {"p": pipeline_id, "v": p[0], "u": upload_id, "t": _now()},
        ).scalar_one()
        return get_run(engine, run_id, conn=conn), False


def get_run(engine: Engine, run_id: int, conn=None) -> dict[str, Any] | None:
    def load(c):
        run = c.execute(text("SELECT * FROM runs WHERE id = :id"), {"id": run_id}).mappings().first()
        if run is None:
            return None
        nodes = [
            {**dict(r), "preview": json.loads(r["preview"]) if r["preview"] else None}
            for r in c.execute(text("SELECT * FROM node_runs WHERE run_id = :id"), {"id": run_id}).mappings()
        ]
        staged = {r[0]: r[1] for r in c.execute(text("SELECT status, COUNT(*) FROM staging_rows WHERE run_id = :id GROUP BY status"), {"id": run_id})}
        return {**dict(run), "nodes": nodes, "staging": staged}

    if conn is not None:
        return load(conn)
    with engine.connect() as c:
        return load(c)


def list_runs(engine: Engine, pipeline_id: int | None = None, limit: int = 50, before: int | None = None) -> list[dict[str, Any]]:
    sql = "SELECT * FROM runs WHERE 1 = 1"
    params: dict[str, Any] = {"limit": max(1, min(limit, 200))}
    if pipeline_id is not None:
        sql += " AND pipeline_id = :p"
        params["p"] = pipeline_id
    if before is not None:
        sql += " AND id < :before"
        params["before"] = before
    sql += " ORDER BY id DESC LIMIT :limit"
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(text(sql), params).mappings()]
