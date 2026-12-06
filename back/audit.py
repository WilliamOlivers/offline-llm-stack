"""Append-only audit log of tool calls. Message contents are deliberately not logged."""
import json
import threading
from datetime import datetime, timezone
from pathlib import Path

_lock = threading.Lock()


def log(path: Path, **fields) -> None:
    record = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), **fields}
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _lock, path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
