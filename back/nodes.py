"""Pipeline node types. Adding a node = one config model + one decorated function here.

Nodes pass a payload dict to each other: {"kind": "rows" | "text" | "image", ..., "meta": {...}}.
- rows:  {"rows": [{col: value, ...}, ...]}
- text:  {"text": "..."}
- image: {"media_type": "image/png", "data": b"..."}
A node raises NodeError for a permanent problem (bad file, bad config); model/network errors (LLMError,
httpx errors) are transient and make the worker retry the run.
"""
from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import text as sql
from sqlalchemy.engine import Engine

from . import targets
from .llm import LLMClient, LLMError

MAX_ROWS = 100_000
MAX_TEXT_CHARS = 2_000_000
MAX_CHUNKS = 200
MAX_PDF_PAGES = 2_000
Target = Literal["incidents", "assets", "failure_modes"]


class NodeError(Exception):
    """Permanent failure: retrying the same input will not help."""


@dataclass
class NodeContext:
    engine: Engine
    run_id: int
    node_id: str
    upload: dict[str, Any]
    read_upload: Callable[[], bytes]
    llm: Callable[[str | None, bool], LLMClient]  # (model or None, vision?) -> client
    heartbeat: Callable[[], None]
    provenance: dict[str, Any]


@dataclass(frozen=True)
class NodeType:
    name: str
    label: str
    description: str
    accepts: tuple[str, ...]  # input kinds; empty = source node (reads the run's file)
    produces: tuple[str, ...]
    config: type[BaseModel]
    fn: Callable[[NodeContext, BaseModel, dict[str, Any] | None], dict[str, Any]]

    def describe(self) -> dict[str, Any]:
        return {
            "type": self.name,
            "label": self.label,
            "description": self.description,
            "accepts": list(self.accepts),
            "produces": list(self.produces),
            "config_schema": self.config.model_json_schema(),
        }


REGISTRY: dict[str, NodeType] = {}


def node(name: str, label: str, description: str, accepts: tuple[str, ...], produces: tuple[str, ...], config: type[BaseModel]):
    def decorator(fn):
        REGISTRY[name] = NodeType(name, label, description, accepts, produces, config, fn)
        return fn

    return decorator


class _Config(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------- Source ----------

class FileSourceConfig(_Config):
    sheet: str | None = Field(None, title="Feuille Excel", description="Vide = première feuille", max_length=100)
    fill_down_columns: list[str] = Field(
        default_factory=list, title="Recopier vers le bas", description="Colonnes dont les cellules vides reprennent la valeur du dessus (cellules fusionnées)", max_length=50
    )


def _cell(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.date().isoformat() if value.time() == datetime.min.time() else value.isoformat(timespec="minutes")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        return value.strip() or None
    return value


def _header(values: list[Any]) -> list[str]:
    names, seen = [], {}
    for i, v in enumerate(values, start=1):
        name = str(v).strip() if v not in (None, "") else f"colonne_{i}"
        seen[name] = seen.get(name, 0) + 1
        names.append(name if seen[name] == 1 else f"{name}_{seen[name]}")
    return names


def _decode(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")  # Excel's default export on French Windows


def _read_csv(data: bytes) -> list[dict[str, Any]]:
    content = _decode(data)
    try:
        dialect = csv.Sniffer().sniff(content[:8192], delimiters=",;\t")
        delimiter = dialect.delimiter
    except csv.Error:
        delimiter = ","
    reader = csv.reader(io.StringIO(content), delimiter=delimiter)
    try:
        header = _header(next(reader))
    except StopIteration:
        raise NodeError("CSV vide")
    rows = []
    for values in reader:
        if not any(v.strip() for v in values):
            continue
        rows.append({h: _cell(v) for h, v in zip(header, values)})
        if len(rows) > MAX_ROWS:
            raise NodeError(f"plus de {MAX_ROWS} lignes : découpez le fichier")
    return rows


def _read_xlsx(data: bytes, sheet: str | None) -> list[dict[str, Any]]:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        if sheet:
            if sheet not in wb.sheetnames:
                raise NodeError(f"feuille « {sheet} » absente (feuilles : {', '.join(wb.sheetnames)})")
            ws = wb[sheet]
        else:
            ws = wb.worksheets[0]
        header, rows = None, []
        for values in ws.iter_rows(values_only=True):
            if not any(v not in (None, "") for v in values):
                continue
            if header is None:
                header = _header(list(values))
                continue
            rows.append({h: _cell(v) for h, v in zip(header, values)})
            if len(rows) > MAX_ROWS:
                raise NodeError(f"plus de {MAX_ROWS} lignes : découpez le fichier")
        return rows
    finally:
        wb.close()


def _read_docx(data: bytes) -> str:
    from docx import Document

    doc = Document(io.BytesIO(data))
    parts = [p.text for p in doc.paragraphs if p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            parts.append(" | ".join(c.text.strip() for c in row.cells))
    return "\n\n".join(parts)


def _read_pdf(data: bytes) -> str:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise NodeError("PDF protégé par mot de passe")
        if len(reader.pages) > MAX_PDF_PAGES:
            raise NodeError(f"PDF de plus de {MAX_PDF_PAGES} pages")
        pages = [(page.extract_text() or "").strip() for page in reader.pages]
    except PdfReadError as exc:
        raise NodeError(f"PDF illisible : {exc}") from exc
    content = "\n\n".join(f"[page {i}]\n{t}" for i, t in enumerate(pages, start=1) if t)
    if len(content.replace("[page", "").strip()) < 20:
        raise NodeError("PDF sans texte (probablement scanné) : exportez les pages en images et utilisez un nœud Vision")
    return content


@node("file_source", "Fichier", "Lit le fichier déposé : tableau (CSV, Excel), texte (PDF, Word, TXT, MD) ou image.", (), ("rows", "text", "image"), FileSourceConfig)
def file_source(ctx: NodeContext, config: FileSourceConfig, _: dict | None) -> dict[str, Any]:
    kind = ctx.upload["kind"]
    data = ctx.read_upload()
    meta = {"filename": ctx.upload["filename"], "file_kind": kind}
    if kind in ("csv", "xlsx"):
        rows = _read_csv(data) if kind == "csv" else _read_xlsx(data, config.sheet)
        if config.fill_down_columns:
            columns = set(rows[0]) if rows else set()
            missing = [c for c in config.fill_down_columns if c not in columns]
            if missing:
                raise NodeError(f"colonnes à recopier absentes : {', '.join(missing)}")
            last: dict[str, Any] = {}
            for row in rows:
                for c in config.fill_down_columns:
                    if row.get(c) is None:
                        row[c] = last.get(c)
                    last[c] = row[c]
        return {"kind": "rows", "rows": rows, "meta": meta}
    if kind in ("png", "jpeg"):
        return {"kind": "image", "media_type": ctx.upload["media_type"], "data": data, "meta": meta}
    content = {"pdf": _read_pdf, "docx": _read_docx}.get(kind, _decode)(data)
    if len(content) > MAX_TEXT_CHARS:
        raise NodeError(f"texte de plus de {MAX_TEXT_CHARS} caractères")
    return {"kind": "text", "text": content, "meta": meta}


# ---------- Transform ----------

class MapColumnsConfig(_Config):
    mapping: dict[str, str] = Field(default_factory=dict, title="Correspondance", description="Colonne cible -> colonne du fichier")
    constants: dict[str, str | int | float | None] = Field(default_factory=dict, title="Valeurs fixes", description="Colonne cible -> valeur")

    @field_validator("mapping", "constants")
    @classmethod
    def _small(cls, v: dict) -> dict:
        if len(v) > 100 or any(len(str(k)) > 100 for k in v):
            raise ValueError("au plus 100 colonnes de 100 caractères")
        return v


@node("map_columns", "Correspondance de colonnes", "Renomme les colonnes du fichier vers celles de la table cible.", ("rows",), ("rows",), MapColumnsConfig)
def map_columns(ctx: NodeContext, config: MapColumnsConfig, inp: dict[str, Any]) -> dict[str, Any]:
    rows = inp["rows"]
    available = set().union(*(r.keys() for r in rows)) if rows else set()
    missing = sorted(set(config.mapping.values()) - available)
    if rows and missing:
        raise NodeError(f"colonnes absentes du fichier : {', '.join(missing)} (disponibles : {', '.join(sorted(available)[:30])})")
    out = [{**{t: r.get(s) for t, s in config.mapping.items()}, **config.constants} for r in rows]
    return {"kind": "rows", "rows": out, "meta": inp.get("meta", {})}


# ---------- Model extraction ----------

class ExtractConfig(_Config):
    target: Target = Field("incidents", title="Table cible")
    instructions: str = Field("", title="Consignes", description="Précisions pour le modèle (vocabulaire, cas particuliers)", max_length=4000)
    model: str | None = Field(None, title="Modèle", description="Vide = modèle d'extraction par défaut", max_length=200)
    chunk_chars: int = Field(6000, title="Taille des morceaux", description="Caractères envoyés au modèle par appel", ge=500, le=50_000)


class VisionConfig(_Config):
    target: Target = Field("incidents", title="Table cible")
    instructions: str = Field("", title="Consignes", max_length=4000)
    model: str | None = Field(None, title="Modèle de vision", description="Vide = modèle de vision par défaut", max_length=200)


SYSTEM = (
    "Tu extrais des données structurées pour la table « {label} ». Réponds uniquement avec le JSON demandé.\n"
    "N'invente rien : une valeur absente du document vaut null, une ligne absente n'est pas créée.\n"
    "Dates au format AAAA-MM-JJ, nombres avec un point décimal, sans unité."
)


def _chunks(content: str, size: int) -> list[str]:
    chunks, current = [], ""
    for para in content.split("\n\n"):
        while len(para) > size:  # a single huge paragraph: hard split
            chunks.append(para[:size])
            para = para[size:]
        if len(current) + len(para) + 2 > size and current:
            chunks.append(current)
            current = ""
        current = f"{current}\n\n{para}" if current else para
    if current.strip():
        chunks.append(current)
    return chunks


def _extract(ctx: NodeContext, target: str, instructions: str, model: str | None, vision: bool, content: Any, index: int) -> tuple[list[dict], str]:
    system = SYSTEM.format(label=targets.LABELS[target]) + (f"\n\nConsignes :\n{instructions}" if instructions else "")
    client = ctx.llm(model, vision)
    result = client.extract_json([{"role": "system", "content": system}, {"role": "user", "content": content}], targets.json_schema(target))
    rows = result.get("rows") if isinstance(result, dict) else None
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise LLMError("réponse du modèle hors schéma (attendu : {\"rows\": [...]})")  # transient: a retry may succeed
    return [{**r, "_meta": {"part": index}} for r in rows], client.current_model


def _extract_meta(inp: dict, target: str, instructions: str, model_name: str) -> dict[str, Any]:
    return {
        **inp.get("meta", {}),
        "target": target,
        "model": model_name,
        "instructions_sha256": hashlib.sha256(instructions.encode()).hexdigest()[:16],
    }


@node("llm_extract", "Extraction (texte)", "Le modèle lit le texte et en extrait des lignes pour la table cible.", ("text",), ("rows",), ExtractConfig)
def llm_extract(ctx: NodeContext, config: ExtractConfig, inp: dict[str, Any]) -> dict[str, Any]:
    parts = _chunks(inp["text"], config.chunk_chars)
    if len(parts) > MAX_CHUNKS:
        raise NodeError(f"document trop long ({len(parts)} morceaux, maximum {MAX_CHUNKS})")
    rows, model_name = [], config.model or ""
    for i, part in enumerate(parts):
        found, model_name = _extract(ctx, config.target, config.instructions, config.model, False, part, i)
        rows += found
        ctx.heartbeat()
    return {"kind": "rows", "rows": rows, "meta": _extract_meta(inp, config.target, config.instructions, model_name)}


@node("vlm_extract", "Extraction (image)", "Le modèle de vision lit l'image (fiche, photo, scan) et en extrait des lignes.", ("image",), ("rows",), VisionConfig)
def vlm_extract(ctx: NodeContext, config: VisionConfig, inp: dict[str, Any]) -> dict[str, Any]:
    url = f"data:{inp['media_type']};base64,{base64.b64encode(inp['data']).decode()}"
    content = [{"type": "text", "text": "Extrais les données de cette image."}, {"type": "image_url", "image_url": {"url": url}}]
    rows, model_name = _extract(ctx, config.target, config.instructions, config.model, True, content, 0)
    return {"kind": "rows", "rows": rows, "meta": _extract_meta(inp, config.target, config.instructions, model_name)}


# ---------- Sink ----------

class StagingConfig(_Config):
    target: Target = Field("incidents", title="Table cible")


@node("to_staging", "À valider", "Contrôle les lignes et les place en attente de validation humaine (rien n'est publié sans validation).", ("rows",), ("rows",), StagingConfig)
def to_staging(ctx: NodeContext, config: StagingConfig, inp: dict[str, Any]) -> dict[str, Any]:
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    records, clean_rows, with_errors = [], [], 0
    for i, row in enumerate(inp["rows"]):
        row = dict(row)
        row_meta = row.pop("_meta", {})
        clean, errors = targets.validate(config.target, row)
        with_errors += bool(errors)
        clean_rows.append({**clean, "_errors": errors})
        provenance = {**ctx.provenance, **inp.get("meta", {}), **row_meta, "node": ctx.node_id}
        records.append(
            {
                "run_id": ctx.run_id,
                "target": config.target,
                "row_index": i,
                "data": json.dumps(clean, ensure_ascii=False, default=str),
                "errors": json.dumps(errors, ensure_ascii=False),
                "provenance": json.dumps(provenance, ensure_ascii=False, default=str),
                "created_at": now,
            }
        )
    with ctx.engine.begin() as conn:  # replace: a retried run never duplicates its staging rows
        conn.execute(sql("DELETE FROM staging_rows WHERE run_id = :r"), {"r": ctx.run_id})
        if records:
            conn.execute(
                sql(
                    "INSERT INTO staging_rows (run_id, target, row_index, data, errors, status, provenance, created_at) "
                    "VALUES (:run_id, :target, :row_index, :data, :errors, 'pending', :provenance, :created_at)"
                ),
                records,
            )
    meta = {**inp.get("meta", {}), "staged": len(records), "with_errors": with_errors, "target": config.target}
    return {"kind": "rows", "rows": clean_rows, "meta": meta}


# ---------- Helpers ----------

def preview(payload: dict[str, Any], max_rows: int = 20, max_chars: int = 3000) -> dict[str, Any]:
    """Small JSON-safe summary of a payload, shown when a node is clicked."""
    out: dict[str, Any] = {"kind": payload["kind"], "meta": payload.get("meta", {})}
    if payload["kind"] == "rows":
        rows = [{k: v for k, v in r.items() if k != "_meta"} for r in payload["rows"][:max_rows]]
        out.update(count=len(payload["rows"]), rows=rows, columns=sorted(set().union(*(r.keys() for r in rows))) if rows else [])
    elif payload["kind"] == "text":
        out.update(chars=len(payload["text"]), text=payload["text"][:max_chars])
    else:
        out.update(media_type=payload["media_type"], bytes=len(payload["data"]))
    return out


def node_types() -> list[dict[str, Any]]:
    return [t.describe() for t in REGISTRY.values()]
