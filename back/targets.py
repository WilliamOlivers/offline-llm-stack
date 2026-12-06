"""Target tables for extracted data: field specs, the JSON schema given to the model, and row validation.

The model is asked for this schema (structured output), but its answers are never trusted as-is: validate()
normalises what it safely can (French dates, "3,5 h") and reports the rest as errors for the reviewer.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

ASSET_ID = r"^[A-Za-z0-9_-]{1,32}$"
ISO_DATE = r"^\d{4}-\d{2}-\d{2}$"


@dataclass(frozen=True)
class Field:
    name: str
    type: str  # string, integer, number, date
    required: bool = False
    description: str = ""
    minimum: float | None = None
    maximum: float | None = None
    pattern: str | None = None


TARGETS: dict[str, list[Field]] = {
    "incidents": [
        Field("asset_id", "string", True, "Identifiant du moyen, ex. A-001", pattern=ASSET_ID),
        Field("date", "date", True, "Date de l'incident (AAAA-MM-JJ)"),
        Field("category", "string", description="mechanical, electrical, software ou other"),
        Field("description", "string", True, "Description courte de l'incident"),
        Field("downtime_h", "number", description="Durée d'arrêt en heures", minimum=0),
    ],
    "assets": [
        Field("id", "string", True, "Identifiant du moyen, ex. A-001", pattern=ASSET_ID),
        Field("name", "string", True, "Nom du moyen"),
        Field("site", "string", description="Site"),
        Field("criticality", "integer", description="Criticité (1 = la plus haute)", minimum=0),
        Field("status", "string", description="Statut, ex. in service"),
    ],
    "failure_modes": [
        Field("asset_id", "string", True, "Identifiant du moyen", pattern=ASSET_ID),
        Field("mode", "string", True, "Mode de défaillance"),
        Field("severity", "integer", description="Gravité 1-10", minimum=1, maximum=10),
        Field("occurrence", "integer", description="Occurrence 1-10", minimum=1, maximum=10),
        Field("detection", "integer", description="Détection 1-10", minimum=1, maximum=10),
        Field("action", "string", description="Action corrective"),
        Field("action_status", "string", description="Open, In progress ou Done"),
        Field("action_due", "date", description="Échéance de l'action (AAAA-MM-JJ)"),
        Field("action_owner", "string", description="Responsable de l'action"),
    ],
}
LABELS = {"incidents": "Incidents", "assets": "Moyens", "failure_modes": "Modes de défaillance (AMDEC)"}


def json_schema(target: str) -> dict[str, Any]:
    """Schema for structured output: {"rows": [ {...}, ... ]}."""
    props: dict[str, Any] = {}
    for f in TARGETS[target]:
        base = {"date": "string", "string": "string", "integer": "integer", "number": "number"}[f.type]
        prop: dict[str, Any] = {"type": base if f.required else [base, "null"], "description": f.description}
        if f.type == "date":
            prop["pattern"] = ISO_DATE
        props[f.name] = prop
    item = {"type": "object", "properties": props, "required": [f.name for f in TARGETS[target] if f.required]}
    return {"type": "object", "properties": {"rows": {"type": "array", "items": item}}, "required": ["rows"]}


MONTHS = {
    "janvier": 1, "janv": 1, "février": 2, "fevrier": 2, "févr": 2, "fevr": 2, "mars": 3, "avril": 4, "avr": 4,
    "mai": 5, "juin": 6, "juillet": 7, "juil": 7, "août": 8, "aout": 8, "septembre": 9, "sept": 9,
    "octobre": 10, "oct": 10, "novembre": 11, "nov": 11, "décembre": 12, "decembre": 12, "déc": 12, "dec": 12,
}
_DMY = re.compile(r"^(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})$")
_DAY_MONTH_YEAR = re.compile(r"^(?:le\s+)?(\d{1,2})(?:er)?\s+([a-zéûô]+)\.?\s+(\d{4})$")
_NUMBER = re.compile(r"^(-?\d+(?:[.,]\d+)?)\s*(?:h|heures?|hrs?)?$")


def parse_date(value: Any) -> str | None:
    """ISO date string, or None when the value is not a recognisable date (never guessed)."""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    s = str(value).strip().lower()
    try:
        if re.match(r"^\d{4}-\d{2}-\d{2}", s):
            return date.fromisoformat(s[:10]).isoformat()
        if m := _DMY.match(s):  # French order: day/month/year
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1))).isoformat()
        if (m := _DAY_MONTH_YEAR.match(s)) and m.group(2) in MONTHS:
            return date(int(m.group(3)), MONTHS[m.group(2)], int(m.group(1))).isoformat()
    except ValueError:  # e.g. 31/02/2025
        return None
    return None


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    m = _NUMBER.match(str(value).strip().lower())
    return float(m.group(1).replace(",", ".")) if m else None


def validate(target: str, row: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Return (clean row, errors). Unknown keys are dropped; a bad value is kept as None with an error."""
    clean: dict[str, Any] = {}
    errors: list[str] = []
    for f in TARGETS[target]:
        raw = row.get(f.name)
        if isinstance(raw, str):
            raw = raw.strip() or None
        if raw is None:
            clean[f.name] = None
            if f.required:
                errors.append(f"{f.name} : obligatoire")
            continue
        value: Any = raw
        if f.type == "date":
            value = parse_date(raw)
            if value is None:
                errors.append(f"{f.name} : date illisible « {raw} »")
        elif f.type in ("integer", "number"):
            value = _number(raw)
            if value is None:
                errors.append(f"{f.name} : nombre attendu, reçu « {raw} »")
            elif f.type == "integer":
                if value != int(value):
                    errors.append(f"{f.name} : entier attendu, reçu « {raw} »")
                    value = None
                else:
                    value = int(value)
            if value is not None and ((f.minimum is not None and value < f.minimum) or (f.maximum is not None and value > f.maximum)):
                errors.append(f"{f.name} : hors limites ({value})")
        else:
            value = str(raw)
            if f.pattern and not re.match(f.pattern, value):
                errors.append(f"{f.name} : format invalide « {value} »")
        clean[f.name] = value
    if target == "failure_modes" and all(isinstance(clean.get(k), int) for k in ("severity", "occurrence", "detection")):
        clean["rpn"] = clean["severity"] * clean["occurrence"] * clean["detection"]
    return clean, errors
