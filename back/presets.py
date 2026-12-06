"""Model presets: the presets/<id>.env files, selectable per request from the front end.

A preset file uses the same KEY=VALUE format the Makefile sources, so one file serves both. Only the keys below
are read (anything else, e.g. server-side Ollama settings, is ignored). Files are read once, at start-up.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
DEFAULT_ID = "default"


@dataclass(frozen=True)
class Preset:
    id: str
    label: str
    description: str = ""
    model: str | None = None
    temperature: float | None = None
    timeout: float | None = None
    extra_body: dict[str, Any] | None = None  # None = inherit the server's LLM_EXTRA_BODY, {} = none
    max_tool_rounds: int | None = None


def parse_env(text: str) -> dict[str, str]:
    """KEY=VALUE lines; values may be single/double quoted, unquoted values end at ' #'."""
    values: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if value[:1] in ("'", '"'):
            end = value.find(value[0], 1)
            value = value[1:end] if end > 0 else value[1:]
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0].strip()
        values[key.strip()] = value
    return values


def parse_preset(preset_id: str, text: str) -> Preset:
    v = parse_env(text)
    extra = None
    if "LLM_EXTRA_BODY" in v:
        extra = json.loads(v["LLM_EXTRA_BODY"] or "{}")
        if not isinstance(extra, dict):
            raise ValueError("LLM_EXTRA_BODY must be a JSON object")
    return Preset(
        id=preset_id,
        label=v.get("PRESET_LABEL") or preset_id,
        description=v.get("PRESET_DESCRIPTION", ""),
        model=v.get("LLM_MODEL") or None,
        temperature=float(v["LLM_TEMPERATURE"]) if v.get("LLM_TEMPERATURE") else None,
        timeout=float(v["LLM_TIMEOUT"]) if v.get("LLM_TIMEOUT") else None,
        extra_body=extra,
        max_tool_rounds=int(v["MAX_TOOL_ROUNDS"]) if v.get("MAX_TOOL_ROUNDS") else None,
    )


def load(directory: Path) -> dict[str, Preset]:
    presets: dict[str, Preset] = {}
    if not directory.is_dir():
        return presets
    for path in sorted(directory.glob("*.env")):
        if not ID_PATTERN.match(path.stem) or path.stem == DEFAULT_ID:
            log.warning("preset %s ignored: invalid or reserved name", path.name)
            continue
        try:
            presets[path.stem] = parse_preset(path.stem, path.read_text(encoding="utf-8"))
        except (ValueError, OSError) as exc:  # bad JSON / number: skip this preset, keep the others
            log.warning("preset %s ignored: %s", path.name, exc)
    return presets
