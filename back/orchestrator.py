"""Tool loop. Yields events so the API layer can stream progress or just wait for the final answer."""
from __future__ import annotations

import json
from typing import Any, AsyncIterator

import anyio

from . import audit, tools
from .config import Settings
from .llm import LLMClient


def clean_messages(messages: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Keep only user/assistant text from the client. Client-sent system/tool messages are dropped."""
    out = []
    for m in messages:
        if m.get("role") in ("user", "assistant") and isinstance(m.get("content"), str) and m["content"].strip():
            out.append({"role": m["role"], "content": m["content"]})
    return out


def _parse_args(raw: Any) -> Any:
    if isinstance(raw, dict):
        return raw
    try:
        return json.loads(raw or "{}")
    except (TypeError, ValueError):
        return None


async def run(
    messages: list[dict[str, Any]],
    ctx: tools.ToolContext,
    llm: LLMClient,
    settings: Settings,
) -> AsyncIterator[dict[str, Any]]:
    system = settings.system_prompt_file.read_text(encoding="utf-8")
    convo: list[dict[str, Any]] = [{"role": "system", "content": system}, *clean_messages(messages)]
    sources: list[dict[str, Any]] = []
    for _ in range(settings.max_tool_rounds):
        reply = await llm.chat(convo, tools=tools.schemas())
        message = reply["choices"][0]["message"]
        calls = message.get("tool_calls") or []
        if not calls:
            yield {"type": "final", "content": message.get("content") or "", "sources": sources}
            return
        convo.append({"role": "assistant", "content": message.get("content") or "", "tool_calls": calls})
        for call in calls:
            name = call["function"]["name"]
            args = _parse_args(call["function"].get("arguments"))
            yield {"type": "tool", "name": name, "status": "start"}
            result = await anyio.to_thread.run_sync(tools.execute, ctx, name, args)
            audit.log(settings.audit_log, tool=name, arguments=args, ok="error" not in result)
            sources.append({"tool": name, "arguments": args if isinstance(args, dict) else {}})
            yield {"type": "tool", "name": name, "status": "end"}
            convo.append(
                {"role": "tool", "tool_call_id": call.get("id", name), "content": json.dumps(result, ensure_ascii=False, default=str)}
            )
    yield {
        "type": "final",
        "content": "Limite d'appels d'outils atteinte sans réponse finale. Reformulez la question.",
        "sources": sources,
    }
