"""Storage for generated files (exports, charts). Files are addressed by random id only."""
import json
import re
import uuid
from pathlib import Path

_ID = re.compile(r"^[0-9a-f]{32}$")


class FileStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def save(self, data: bytes, filename: str, media_type: str) -> dict:
        file_id = uuid.uuid4().hex
        (self.root / file_id).write_bytes(data)
        meta = {"filename": filename, "media_type": media_type}
        (self.root / f"{file_id}.json").write_text(json.dumps(meta))
        return {"file_id": file_id, "filename": filename, "url": f"/files/{file_id}"}

    def get(self, file_id: str):
        if not _ID.match(file_id):
            return None
        path = self.root / file_id
        meta_path = self.root / f"{file_id}.json"
        if not path.is_file() or not meta_path.is_file():
            return None
        meta = json.loads(meta_path.read_text())
        return path, meta["filename"], meta["media_type"]
