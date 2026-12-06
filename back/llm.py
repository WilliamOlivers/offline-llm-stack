"""Client for a local model server (Ollama, llama.cpp server, LM Studio, vLLM, the mock) via its /v1/chat/completions endpoint.

Local servers differ in small ways, so replies are normalised here and the tool loop sees one shape:
- base URL may be given with or without the trailing /v1 (Ollama docs use http://host:11434/v1);
- LLM_MODEL=auto picks the first model the server lists (handy with llama.cpp / LM Studio);
- reasoning models (Qwen3, DeepSeek-R1...) may put <think>...</think> in the content: it is removed;
- tool calls get an id, a type and string arguments even if the server omits them;
- models without a native tool parser often write the call as text (<tool_call>{...}</tool_call> or bare
  JSON): such text is turned into a real tool call when it names a known tool.
"""
from __future__ import annotations

import json
import re
import uuid
from typing import Any

import httpx


class LLMError(Exception):
    pass


THINK = re.compile(r"<think>.*?</think>\s*|^.*?</think>\s*", re.DOTALL)
TOOL_CALL_TAG = re.compile(r"<tool_call>\s*(.*?)\s*(?:</tool_call>|$)", re.DOTALL)
CODE_FENCE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL)


def normalize_base_url(url: str) -> str:
    url = url.rstrip("/")
    return url[: -len("/v1")] if url.endswith("/v1") else url


def _strip_think(content: Any) -> Any:
    if not isinstance(content, str):
        return content
    return THINK.sub("", content, count=1).strip() if "</think>" in content else content


def _as_call(obj: Any, known: set[str]) -> dict[str, Any] | None:
    if not isinstance(obj, dict):
        return None
    if isinstance(obj.get("function"), dict):  # already in the standard tool-call shape
        obj = obj["function"]
    name = obj.get("name")
    args = obj.get("arguments", obj.get("parameters", {}))
    if not isinstance(name, str) or name not in known:
        return None
    return {"function": {"name": name, "arguments": args}}


def _calls_from_text(content: str, known: set[str]) -> list[dict[str, Any]]:
    """Recover tool calls a model wrote as text. Only calls naming a known tool are kept."""
    blocks = TOOL_CALL_TAG.findall(content)
    if not blocks:
        text = content.strip()
        fence = CODE_FENCE.match(text)
        blocks = [fence.group(1) if fence else text]
    calls = []
    for block in blocks:
        try:
            parsed = json.loads(block)
        except ValueError:
            continue
        for item in parsed if isinstance(parsed, list) else [parsed]:
            call = _as_call(item, known)
            if call:
                calls.append(call)
    return calls


def _normalize_call(call: dict[str, Any]) -> dict[str, Any]:
    fn = call.get("function") or {}
    args = fn.get("arguments")
    if not isinstance(args, str):
        args = json.dumps(args if args is not None else {}, ensure_ascii=False)
    return {
        "id": call.get("id") or f"call_{uuid.uuid4().hex[:12]}",
        "type": "function",
        "function": {"name": fn.get("name", ""), "arguments": args},
    }


def normalize_message(message: dict[str, Any], known_tools: set[str]) -> dict[str, Any]:
    content = _strip_think(message.get("content"))
    calls = message.get("tool_calls") or []
    if not calls and known_tools and isinstance(content, str) and content.strip():
        calls = _calls_from_text(content, known_tools)
        if calls:
            content = None
    out = {"role": "assistant", "content": content}
    if calls:
        out["tool_calls"] = [_normalize_call(c) for c in calls]
    return out


class LLMClient:
    def __init__(
        self,
        base_url: str,
        model: str,
        timeout: float,
        transport: httpx.AsyncBaseTransport | None = None,
        temperature: float = 0.2,
        extra_body: dict[str, Any] | None = None,
        sync_transport: httpx.BaseTransport | None = None,
    ):
        self.base_url = normalize_base_url(base_url)
        self.model = model
        self.timeout = timeout
        self.transport = transport
        self.sync_transport = sync_transport
        self.temperature = temperature
        self.extra_body = extra_body or {}
        self._resolved: str | None = None if model in ("", "auto") else model

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self.base_url, timeout=self.timeout, transport=self.transport)

    @property
    def current_model(self) -> str:
        return self._resolved or self.model or "auto"

    async def model_name(self) -> str:
        """Configured model, or with LLM_MODEL=auto the first one the server lists."""
        if self._resolved:
            return self._resolved
        try:
            async with self._client() as client:
                response = await client.get("/v1/models")
            response.raise_for_status()
            self._resolved = response.json()["data"][0]["id"]
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"cannot auto-detect model at {self.base_url}/v1/models: {type(exc).__name__}: {exc}") from exc
        return self._resolved

    def extract_json(self, messages: list[dict[str, Any]], schema: dict[str, Any]) -> Any:
        """Synchronous call constrained to a JSON schema (structured output); returns the parsed JSON.

        Used by pipeline workers. Invalid JSON raises LLMError (transient: a retry may succeed).
        """
        try:
            with httpx.Client(base_url=self.base_url, timeout=self.timeout, transport=self.sync_transport) as client:
                if self._resolved is None:
                    listed = client.get("/v1/models")
                    listed.raise_for_status()
                    self._resolved = listed.json()["data"][0]["id"]
                payload = {
                    **self.extra_body,
                    "model": self._resolved,
                    "messages": messages,
                    "temperature": self.temperature,
                    "stream": False,
                    "response_format": {"type": "json_schema", "json_schema": {"name": "extraction", "schema": schema}},
                }
                response = client.post("/v1/chat/completions", json=payload)
            if response.status_code >= 400:
                raise LLMError(f"HTTP {response.status_code} from model server: {response.text[:500]}")
            content = normalize_message(response.json()["choices"][0]["message"], set())["content"] or ""
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"{type(exc).__name__}: {exc}") from exc
        fence = CODE_FENCE.match(content.strip())
        try:
            return json.loads(fence.group(1) if fence else content)
        except ValueError as exc:
            raise LLMError(f"invalid JSON from model: {content[:200]!r}") from exc

    async def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            **self.extra_body,
            "model": await self.model_name(),
            "messages": messages,
            "temperature": self.temperature,
            "stream": False,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        try:
            async with self._client() as client:
                response = await client.post("/v1/chat/completions", json=payload)
            if response.status_code >= 400:
                raise LLMError(f"HTTP {response.status_code} from model server: {response.text[:500]}")
            data = response.json()
            known = {t["function"]["name"] for t in tools or []}
            data["choices"][0]["message"] = normalize_message(data["choices"][0]["message"], known)
            return data
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
            raise LLMError(f"{type(exc).__name__}: {exc}") from exc
