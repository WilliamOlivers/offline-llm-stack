"""Uploaded source files, stored once by SHA-256 of their content (re-uploading the same file is free).

The kind is decided from the content (magic bytes, zip members), not only from the extension, and archives are
checked for decompression bombs before anyone opens them.
"""
from __future__ import annotations

import hashlib
import io
import os
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Engine

ID = re.compile(r"^[0-9a-f]{64}$")
MAX_UNZIPPED = 200 * 1024 * 1024
MEDIA_TYPES = {
    "pdf": "application/pdf",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "csv": "text/csv",
    "text": "text/plain",
    "png": "image/png",
    "jpeg": "image/jpeg",
}
IMAGE_KINDS = ("png", "jpeg")


class UploadError(ValueError):
    pass


def detect_kind(data: bytes, filename: str) -> str:
    ext = Path(filename).suffix.lower()
    if data.startswith(b"%PDF-"):
        return "pdf"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                infos = zf.infolist()
                if sum(i.file_size for i in infos) > MAX_UNZIPPED:
                    raise UploadError("archive trop volumineuse une fois décompressée")
                names = {i.filename for i in infos}
        except zipfile.BadZipFile as exc:
            raise UploadError("fichier Office illisible") from exc
        if "xl/workbook.xml" in names:
            return "xlsx"
        if "word/document.xml" in names:
            return "docx"
        raise UploadError("archive non prise en charge (attendu : .xlsx ou .docx)")
    if ext in (".csv", ".txt", ".md"):
        if b"\x00" in data[:4096]:
            raise UploadError("fichier texte invalide (contenu binaire)")
        return "csv" if ext == ".csv" else "text"
    raise UploadError("type de fichier non pris en charge (PDF, Excel, Word, CSV, TXT, MD, PNG, JPEG)")


def _safe_name(filename: str) -> str:
    name = Path(filename.replace("\\", "/")).name.strip()
    name = re.sub(r"[\x00-\x1f]", "", name)[:200]
    return name or "fichier"


class UploadStore:
    def __init__(self, engine: Engine, root: Path) -> None:
        self.engine = engine
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def path(self, upload_id: str) -> Path:
        if not ID.match(upload_id):
            raise UploadError("identifiant de fichier invalide")
        return self.root / upload_id

    def save(self, data: bytes, filename: str) -> dict[str, Any]:
        if not data:
            raise UploadError("fichier vide")
        filename = _safe_name(filename)
        kind = detect_kind(data, filename)
        upload_id = hashlib.sha256(data).hexdigest()
        existing = self.get(upload_id)
        if existing:
            return {**existing, "existing": True}
        target = self.path(upload_id)
        tmp = target.with_suffix(".part")
        tmp.write_bytes(data)
        os.replace(tmp, target)  # atomic: a crash never leaves a half-written file under the final name
        row = {
            "id": upload_id,
            "filename": filename,
            "media_type": MEDIA_TYPES[kind],
            "kind": kind,
            "size": len(data),
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        with self.engine.begin() as conn:
            if conn.execute(text("SELECT id FROM uploads WHERE id = :id"), {"id": upload_id}).scalar() is None:
                conn.execute(
                    text("INSERT INTO uploads (id, filename, media_type, kind, size, created_at) VALUES (:id, :filename, :media_type, :kind, :size, :created_at)"),
                    row,
                )
        return {**row, "existing": False}

    def get(self, upload_id: str) -> dict[str, Any] | None:
        if not ID.match(upload_id):
            return None
        with self.engine.connect() as conn:
            row = conn.execute(text("SELECT * FROM uploads WHERE id = :id"), {"id": upload_id}).mappings().first()
        return dict(row) if row else None

    def read(self, upload_id: str) -> bytes:
        return self.path(upload_id).read_bytes()
