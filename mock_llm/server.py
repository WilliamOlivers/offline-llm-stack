"""Fake local model server (same /v1/chat/completions endpoint as Ollama / llama.cpp). Deterministic: picks a tool from keywords, then summarises the tool result.

Lets the front end, the back end and the tool loop be developed and tested with no GPU and no real model.
Run with: uvicorn mock_llm.server:create_app --factory --port 8001
"""
from __future__ import annotations

import json
import re
import time
import uuid
from typing import Any

from fastapi import FastAPI, Request

ASSET = re.compile(r"\b[A-Z]-\d{3}\b")
YEAR = re.compile(r"\b(20\d\d)\b")


def _tool_call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": f"call_{uuid.uuid4().hex[:12]}",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


def _choose(text: str, available: set[str]) -> dict[str, Any] | None:
    low = text.lower()
    asset = (ASSET.search(text) or [None])[0] if ASSET.search(text) else "A-001"
    plan: list[tuple[tuple[str, ...], str, dict[str, Any]]] = [
        (("export", "excel"), "export_history_xlsx", {"asset_id": asset}),
        (("fiche", "health"), "export_health_sheet_docx", {"asset_id": asset}),
        (("trace", "plot", "graph"), "plot_downtime_png", {"asset_id": asset}),
        (("action",), "list_open_actions", {"asset_id": asset, "overdue_only": ("retard" in low or "overdue" in low)}),
        (("historique", "history"), "get_incident_history", {"asset_id": asset, **({"since_year": int(YEAR.search(text).group(1))} if YEAR.search(text) else {})}),
        (("statut", "status"), "get_asset_status", {"asset_id": asset}),
    ]
    for keywords, name, args in plan:
        if any(k in low for k in keywords) and name in available:
            return _tool_call(name, args)
    return None


def _answer_from_tool(messages: list[dict[str, Any]]) -> str:
    last = messages[-1]
    tool_name = "tool"
    for m in reversed(messages[:-1]):
        for call in m.get("tool_calls") or []:
            if call.get("id") == last.get("tool_call_id"):
                tool_name = call["function"]["name"]
    try:
        result = json.loads(last["content"])
    except (TypeError, ValueError):
        return f"[mock] Unreadable result from `{tool_name}`."
    if isinstance(result, dict) and result.get("url"):
        link = f"[{result['filename']}]({result['url']})"
        if str(result["filename"]).endswith(".png"):
            return f"[mock] Graphique généré (source : {tool_name}).\n\n![{result['filename']}]({result['url']})"
        return f"[mock] Fichier généré (source : {tool_name}) : {link}"
    text = json.dumps(result, ensure_ascii=False, indent=1)
    if len(text) > 700:
        text = text[:700] + "\n..."
    return f"[mock] Résultat de `{tool_name}` :\n\n```json\n{text}\n```"


DATE = re.compile(r"\b(\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4})\b")
HOURS = re.compile(r"(\d+(?:[.,]\d+)?)\s*h\b")


def _structured(body: dict[str, Any]) -> str:
    """Structured output: one row per sentence naming an asset, only with the fields the schema asks for.
    An image (vision request) gives one fixed row, so vision pipelines can be tested too."""
    schema = body["response_format"]["json_schema"]["schema"]
    fields = schema["properties"]["rows"]["items"]["properties"]
    content = body["messages"][-1]["content"]
    rows = []
    if isinstance(content, list):
        rows.append({"asset_id": "A-003", "id": "A-003", "date": "2025-06-21", "description": "[mock] lu sur l'image", "downtime_h": 6, "name": "Convoyeur", "mode": "Casse courroie"})
    else:
        for sentence in re.split(r"(?<=[.!?\n])\s+", content):
            asset = ASSET.search(sentence)
            if not asset:
                continue
            date_m, hours_m = DATE.search(sentence), HOURS.search(sentence)
            rows.append(
                {
                    "asset_id": asset.group(0),
                    "id": asset.group(0),
                    "date": date_m.group(1) if date_m else None,
                    "description": sentence.strip()[:200],
                    "downtime_h": float(hours_m.group(1).replace(",", ".")) if hours_m else None,
                    "name": sentence.strip()[:60],
                    "mode": sentence.strip()[:60],
                }
            )
    return json.dumps({"rows": [{k: v for k, v in r.items() if k in fields} for r in rows]}, ensure_ascii=False)


def respond(body: dict[str, Any]) -> dict[str, Any]:
    """One chat completion for a request body (pure function: usable from any transport)."""
    messages = body.get("messages", [])
    available = {t["function"]["name"] for t in body.get("tools", [])}
    message: dict[str, Any]
    if body.get("response_format", {}).get("type") == "json_schema":
        message = {"role": "assistant", "content": _structured(body)}
    elif messages and messages[-1].get("role") == "tool":
        message = {"role": "assistant", "content": _answer_from_tool(messages)}
    else:
        user_text = next((m["content"] for m in reversed(messages) if m.get("role") == "user"), "")
        call = _choose(user_text, available)
        if call:
            message = {"role": "assistant", "content": None, "tool_calls": [call]}
        else:
            message = {"role": "assistant", "content": "[mock] Je n'ai pas d'outil adapté à cette question : non trouvé."}
    return {
        "id": f"mock-{uuid.uuid4().hex[:12]}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": body.get("model", "mock"),
        "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls" if message.get("tool_calls") else "stop"}],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }


def sync_transport() -> "httpx.MockTransport":
    """In-process transport for synchronous clients (pipeline worker tests)."""
    import httpx

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"object": "list", "data": [{"id": "mock-model", "object": "model"}]})
        return httpx.Response(200, json=respond(json.loads(request.content)))

    return httpx.MockTransport(handle)


def create_app() -> FastAPI:
    app = FastAPI(title="Mock LLM")

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/v1/models")
    async def models() -> dict[str, Any]:
        return {"object": "list", "data": [{"id": "mock-model", "object": "model"}]}

    @app.post("/v1/chat/completions")
    async def completions(request: Request) -> dict[str, Any]:
        return respond(await request.json())

    return app
