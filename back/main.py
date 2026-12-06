"""HTTP API. Run with: uvicorn back.main:create_app --factory --port 8080"""
from __future__ import annotations

import copy
import json
import re
import time
import uuid
from typing import Any, Literal

import anyio
import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import audit, orchestrator, tools
from . import datasets as datasets_mod
from . import pipelines as pipelines_mod
from . import presets as presets_mod
from .nodes import node_types
from .uploads import UploadError, UploadStore
from .config import Settings
from .db import make_engine
from .files import FileStore
from .llm import LLMClient, LLMError
from .migrate import migrate


class Message(BaseModel):
    role: Literal["user", "assistant", "system", "tool"]
    content: str | None = Field(default=None, max_length=20000)


class ChatRequest(BaseModel):
    model: str | None = None
    messages: list[Message] = Field(min_length=1, max_length=50)
    stream: bool = False
    x_preset: str | None = Field(default=None, max_length=64)  # extension: id from GET /v1/presets


class DatasetPatch(BaseModel):
    enabled: bool


class PipelineIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    graph: dict[str, Any]


class PipelineUpdate(BaseModel):
    graph: dict[str, Any]


class RunIn(BaseModel):
    upload_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    force: bool = False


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
    migrate(engine)  # idempotent; serialised by an advisory lock on PostgreSQL
    files = FileStore(settings.files_dir)
    uploads = UploadStore(engine, settings.uploads_dir)
    ctx = tools.ToolContext(engine=engine, files=files)
    llm = LLMClient(
        settings.llm_base_url,
        settings.llm_model,
        settings.llm_timeout,
        transport=llm_transport,
        temperature=settings.llm_temperature,
        extra_body=settings.llm_extra_body,
    )

    presets = presets_mod.load(settings.presets_dir)
    preset_clients: dict[str, tuple[LLMClient, Settings]] = {}

    def resolve(preset_id: str | None) -> tuple[LLMClient, Settings]:
        """Model client + settings for a preset; the server's own configuration when none is asked for."""
        if not preset_id or preset_id == presets_mod.DEFAULT_ID:
            return llm, settings
        preset = presets.get(preset_id)
        if preset is None:
            raise HTTPException(status_code=400, detail=f"unknown preset: {preset_id}")
        if preset_id not in preset_clients:
            client = LLMClient(
                settings.llm_base_url,
                preset.model or settings.llm_model,
                preset.timeout or settings.llm_timeout,
                transport=llm_transport,
                temperature=settings.llm_temperature if preset.temperature is None else preset.temperature,
                extra_body=settings.llm_extra_body if preset.extra_body is None else preset.extra_body,
            )
            preset_settings = copy.copy(settings)
            if preset.max_tool_rounds is not None:
                preset_settings.max_tool_rounds = preset.max_tool_rounds
            preset_clients[preset_id] = (client, preset_settings)
        return preset_clients[preset_id]

    @app.exception_handler(LLMError)
    async def llm_error_handler(_: Request, exc: LLMError) -> JSONResponse:
        return JSONResponse(status_code=502, content={"error": {"message": str(exc), "type": "upstream_error"}})

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/v1/models")
    async def models() -> dict[str, Any]:
        return {"object": "list", "data": [{"id": await llm.model_name(), "object": "model", "owned_by": "local"}]}

    @app.get("/v1/presets")
    async def list_presets() -> dict[str, Any]:
        """Model presets the front end can offer. "default" is the server's own configuration."""
        entries = [{"id": presets_mod.DEFAULT_ID, "label": "Défaut", "description": "Configuration du serveur", "model": llm.current_model}]
        entries += [
            {"id": p.id, "label": p.label, "description": p.description, "model": p.model or settings.llm_model}
            for p in presets.values()
        ]
        return {"object": "list", "default": presets_mod.DEFAULT_ID, "data": entries}

    @app.post("/v1/chat/completions", response_model=ChatCompletion)
    async def chat(body: ChatRequest):
        messages = [m.model_dump() for m in body.messages]
        if not orchestrator.clean_messages(messages):
            raise HTTPException(status_code=400, detail="no user message")
        chat_llm, chat_settings = resolve(body.x_preset)
        cid = f"chatcmpl-{uuid.uuid4().hex[:24]}"
        model = chat_llm.current_model

        if not body.stream:
            final: dict[str, Any] = {}
            async for event in orchestrator.run(messages, ctx, chat_llm, chat_settings):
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
                async for event in orchestrator.run(messages, ctx, chat_llm, chat_settings):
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

    @app.get("/v1/datasets")
    async def list_datasets() -> dict[str, Any]:
        return {"object": "list", "data": await anyio.to_thread.run_sync(datasets_mod.list_datasets, engine)}

    @app.patch("/v1/datasets/{dataset_id}")
    async def patch_dataset(dataset_id: int, body: DatasetPatch) -> dict[str, Any]:
        updated = await anyio.to_thread.run_sync(datasets_mod.set_enabled, engine, dataset_id, body.enabled)
        if updated is None:
            raise HTTPException(status_code=404, detail="dataset not found")
        audit.log(settings.audit_log, event="dataset_visibility", dataset_id=dataset_id, enabled=body.enabled)
        return updated

    @app.delete("/v1/datasets/{dataset_id}")
    async def delete_dataset(dataset_id: int) -> dict[str, Any]:
        removed = await anyio.to_thread.run_sync(datasets_mod.delete, engine, dataset_id)
        if removed is None:
            raise HTTPException(status_code=404, detail="dataset not found")
        audit.log(settings.audit_log, event="dataset_deleted", dataset_id=dataset_id, rows=removed)
        return {"id": dataset_id, "deleted": True, "rows": removed}

    # ---------- Ingestion pipelines (runs are executed by back.worker) ----------

    def graph_error(exc: pipelines_mod.GraphError) -> HTTPException:
        return HTTPException(status_code=422, detail={"message": "pipeline invalide", "errors": exc.errors})

    @app.get("/v1/node-types")
    async def list_node_types() -> dict[str, Any]:
        return {"object": "list", "data": node_types()}

    @app.post("/v1/uploads")
    async def upload(request: Request, filename: str) -> dict[str, Any]:
        """Raw file body (no multipart dependency); the name is a query parameter."""
        limit = settings.max_upload_mb * 1024 * 1024
        if int(request.headers.get("content-length") or 0) > limit:
            raise HTTPException(status_code=413, detail=f"fichier trop volumineux (max {settings.max_upload_mb} Mo)")
        chunks, size = [], 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > limit:
                raise HTTPException(status_code=413, detail=f"fichier trop volumineux (max {settings.max_upload_mb} Mo)")
            chunks.append(chunk)
        try:
            saved = await anyio.to_thread.run_sync(uploads.save, b"".join(chunks), filename)
        except UploadError as exc:
            raise HTTPException(status_code=415, detail=str(exc))
        if not saved["existing"]:
            audit.log(settings.audit_log, event="upload", upload_id=saved["id"], filename=saved["filename"], size=saved["size"])
        return saved

    @app.get("/v1/pipelines")
    async def list_pipelines() -> dict[str, Any]:
        return {"object": "list", "data": await anyio.to_thread.run_sync(pipelines_mod.list_pipelines, engine)}

    @app.post("/v1/pipelines", status_code=201)
    async def create_pipeline(body: PipelineIn) -> dict[str, Any]:
        try:
            created = await anyio.to_thread.run_sync(pipelines_mod.create, engine, body.name, body.graph)
        except pipelines_mod.GraphError as exc:
            raise graph_error(exc)
        except pipelines_mod.Conflict as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        audit.log(settings.audit_log, event="pipeline_created", pipeline_id=created["id"], version=created["version"])
        return created

    @app.get("/v1/pipelines/{pipeline_id}")
    async def get_pipeline(pipeline_id: int, version: int | None = None) -> dict[str, Any]:
        found = await anyio.to_thread.run_sync(pipelines_mod.get, engine, pipeline_id, version)
        if found is None:
            raise HTTPException(status_code=404, detail="pipeline not found")
        return found

    @app.put("/v1/pipelines/{pipeline_id}")
    async def update_pipeline(pipeline_id: int, body: PipelineUpdate) -> dict[str, Any]:
        try:
            saved = await anyio.to_thread.run_sync(pipelines_mod.save_version, engine, pipeline_id, body.graph)
        except pipelines_mod.GraphError as exc:
            raise graph_error(exc)
        if saved is None:
            raise HTTPException(status_code=404, detail="pipeline not found")
        audit.log(settings.audit_log, event="pipeline_saved", pipeline_id=pipeline_id, version=saved["version"])
        return saved

    @app.post("/v1/pipelines/{pipeline_id}/runs", status_code=202)
    async def start_run(pipeline_id: int, body: RunIn) -> dict[str, Any]:
        try:
            run, reused = await anyio.to_thread.run_sync(pipelines_mod.enqueue, engine, pipeline_id, body.upload_id, body.force)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        if not reused:
            audit.log(settings.audit_log, event="run_queued", run_id=run["id"], pipeline_id=pipeline_id, upload_id=body.upload_id)
        return {**run, "reused": reused}

    @app.get("/v1/runs")
    async def list_runs(pipeline_id: int | None = None, limit: int = 50, before: int | None = None) -> dict[str, Any]:
        return {"object": "list", "data": await anyio.to_thread.run_sync(pipelines_mod.list_runs, engine, pipeline_id, limit, before)}

    @app.get("/v1/runs/{run_id}")
    async def get_run(run_id: int) -> dict[str, Any]:
        found = await anyio.to_thread.run_sync(pipelines_mod.get_run, engine, run_id)
        if found is None:
            raise HTTPException(status_code=404, detail="run not found")
        return found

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
