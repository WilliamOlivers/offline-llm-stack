"""HTTP API. Run with: uvicorn back.main:create_app --factory --port 8080"""
from __future__ import annotations

import json
import re
import time
import uuid
from typing import Any, Literal

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import orchestrator, tools
from .config import Settings
from .db import make_engine
from .files import FileStore
from .llm import LLMClient, LLMError


class Message(BaseModel):
    role: Literal["user", "assistant", "system", "tool"]
    content: str | None = Field(default=None, max_length=20000)


class ChatRequest(BaseModel):
    model: str | None = None
    messages: list[Message] = Field(min_length=1, max_length=50)
    stream: bool = False


class Source(BaseModel):
    tool: str
    arguments: dict[str, Any] = {}


class ChatCompletion(BaseModel):
    id: str
    object: str = "chat.completion"
    created: int
    model: str
    choices: list[dict[str, Any]]
    x_sources: list[Source] = []


def _chunk(cid: str, model: str, delta: dict | None = None, finish: str | None = None, **extra: Any) -> str:
    body = {
        "id": cid,
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish}],
        **extra,
    }
    return f"data: {json.dumps(body, ensure_ascii=False)}\n\n"


class FrontFiles(StaticFiles):
    """Static front end. "no-cache" makes the browser revalidate (cheap, via ETag) so a front-end update is never
    mixed with stale cached CSS/JS."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


def create_app(settings: Settings | None = None, llm_transport: httpx.AsyncBaseTransport | None = None) -> FastAPI:
    settings = settings or Settings()
    app = FastAPI(title="Offline LLM stack - back end", version="0.1.0")
    app.state.settings = settings
    engine = make_engine(settings.database_url)
    files = FileStore(settings.files_dir)
    ctx = tools.ToolContext(engine=engine, files=files)
    llm = LLMClient(
        settings.llm_base_url,
        settings.llm_model,
        settings.llm_timeout,
        transport=llm_transport,
        temperature=settings.llm_temperature,
        extra_body=settings.llm_extra_body,
    )

    @app.exception_handler(LLMError)
    async def llm_error_handler(_: Request, exc: LLMError) -> JSONResponse:
        return JSONResponse(status_code=502, content={"error": {"message": str(exc), "type": "upstream_error"}})

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/v1/models")
    async def models() -> dict[str, Any]:
        return {"object": "list", "data": [{"id": await llm.model_name(), "object": "model", "owned_by": "local"}]}

    @app.post("/v1/chat/completions", response_model=ChatCompletion)
    async def chat(body: ChatRequest):
        messages = [m.model_dump() for m in body.messages]
        if not orchestrator.clean_messages(messages):
            raise HTTPException(status_code=400, detail="no user message")
        cid = f"chatcmpl-{uuid.uuid4().hex[:24]}"
        model = llm.current_model

        if not body.stream:
            final: dict[str, Any] = {}
            async for event in orchestrator.run(messages, ctx, llm, settings):
                if event["type"] == "final":
                    final = event
            return {
                "id": cid,
                "object": "chat.completion",
                "created": int(time.time()),
                "model": model,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": final["content"]}, "finish_reason": "stop"}],
                "x_sources": final["sources"],
            }

        async def sse():
            try:
                yield _chunk(cid, model, {"role": "assistant"})
                async for event in orchestrator.run(messages, ctx, llm, settings):
                    if event["type"] == "tool":
                        yield _chunk(cid, model, x_event={"type": "tool", "name": event["name"], "status": event["status"]})
                    else:
                        # The tool loop needs complete upstream answers, so the final text is cut into pieces here.
                        for piece in re.findall(r"\S+\s*|\s+", event["content"]):
                            yield _chunk(cid, model, {"content": piece})
                        yield _chunk(cid, model, finish="stop", x_sources=event["sources"])
            except LLMError as exc:
                yield _chunk(cid, model, finish="stop", x_error={"message": str(exc), "type": "upstream_error"})
            yield "data: [DONE]\n\n"

        return StreamingResponse(sse(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.get("/files/{file_id}")
    async def download(file_id: str):
        found = files.get(file_id)
        if found is None:
            raise HTTPException(status_code=404, detail="file not found")
        path, filename, media_type = found
        return FileResponse(path, media_type=media_type, filename=filename)

    @app.get("/assets/{asset_id}")
    async def asset(asset_id: str) -> dict[str, Any]:
        result = tools.execute(ctx, "get_asset_status", {"asset_id": asset_id})
        if "error" in result:
            raise HTTPException(status_code=404, detail=result["error"])
        return result

    if settings.front_dir:
        app.mount("/", FrontFiles(directory=settings.front_dir, html=True), name="front")
    return app
