"""Веб-приложение JClarity (FastAPI): предпросмотр, песочница, экспорт, REST для ИИ и MCP-эндпоинт."""

from __future__ import annotations

import asyncio
import contextlib
import json
import mimetypes
import shutil
import sys
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, File, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from jclarity import __version__
from jclarity.ai import toolkit as tk
from jclarity.ai.manifest import get_ai_tools_schema
from jclarity.ai.orchestrator import AIOrchestrator
from jclarity.compiler import ShaderLanguage, language_for_name
from jclarity.compiler.templates import get_templates
from jclarity.hot_reload import HotReloadWatcher
from jclarity.media.exporter import safe_stem
from jclarity.media.filmstrip import build_filmstrip
from jclarity.media.formats import list_formats
from jclarity.media.probe import classify_by_name, probe_media
from jclarity.media.proxy import ensure_proxy
from jclarity.media.testcard import VARIANTS, testcard_png
from jclarity.pipeline.engine import PipelineError
from jclarity.pipeline.models import PipelineResult, PipelineSpec
from jclarity.services import get_services
from jclarity.tools_locator import find_ffmpeg, find_ffprobe, find_slangc

for _ext, _mime in ((".mkv", "video/x-matroska"), (".mov", "video/quicktime"), (".webm", "video/webm"), (".apng", "image/apng"), (".webp", "image/webp"), (".mp4", "video/mp4")):
    mimetypes.add_type(_mime, _ext)

svc = get_services()
settings = svc.settings
settings.ensure_dirs()
(settings.cache_dir / "proxy").mkdir(parents=True, exist_ok=True)

# ----------------------------------------------------------------------------- MCP (опционально) --
class _McpHolder:
    """Текущий MCP-сервер/ASGI-приложение. Пересоздаются на каждый lifespan: менеджер сессий MCP запускается один раз."""

    server: Any = None
    app: Any = None


mcp_holder = _McpHolder()


class _McpProxy:
    """Тонкий ASGI-прокси: смонтирован один раз, а целевое MCP-приложение подменяется при (пере)запуске lifespan."""

    async def __call__(self, scope, receive, send):
        target = mcp_holder.app
        if target is None:
            if scope["type"] == "http":
                response = JSONResponse({"detail": "MCP-эндпоинт сейчас недоступен (сервер запускается или MCP отключён)."}, status_code=503)
                await response(scope, receive, send)
            elif scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1013})
            return
        await target(scope, receive, send)


@asynccontextmanager
async def lifespan(app: FastAPI):
    svc.hub.bind_loop(asyncio.get_running_loop())
    watcher: Optional[HotReloadWatcher] = None
    if settings.server.hot_reload:
        watcher = HotReloadWatcher(svc.hub, settings.shaders_dir, settings.pipelines_dir, settings.static_dir)
        watcher.start()
    async with contextlib.AsyncExitStack() as stack:
        if settings.mcp.enabled:
            try:
                from jclarity.mcp_server.server import create_http_app, create_mcp_server

                server = create_mcp_server()
                http_app = create_http_app(server, path=settings.mcp.mount_path, host=settings.server.host)
                await stack.enter_async_context(server.session_manager.run())
                mcp_holder.server, mcp_holder.app = server, http_app
            except Exception as exc:  # MCP не должен мешать запуску основного приложения
                print(f"[JClarity] MCP-эндпоинт отключён: {exc}", file=sys.stderr)
        try:
            yield
        finally:
            mcp_holder.server = mcp_holder.app = None
            if watcher:
                watcher.stop()
            svc.jobs.shutdown()


app = FastAPI(title="JClarity", version=__version__, description="Slang shader previewer, sandbox and AI media pipeline", lifespan=lifespan)
orchestrator = AIOrchestrator()


@app.middleware("http")
async def no_cache_for_dev(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path.startswith(("/static", "/api")) or path in ("/", "/sandbox"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(PipelineError)
async def _pipeline_error(_: Request, exc: PipelineError):
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.exception_handler(tk.ToolkitError)
async def _toolkit_error(_: Request, exc: tk.ToolkitError):
    return JSONResponse(status_code=400, content={"detail": str(exc)})


# --------------------------------------------------------------------------------------- страницы --
@app.get("/", include_in_schema=False)
async def page_studio():
    return FileResponse(settings.static_dir / "studio.html")


@app.get("/sandbox", include_in_schema=False)
async def page_sandbox():
    return FileResponse(settings.static_dir / "sandbox.html")


# ------------------------------------------------------------------------------------ служебное --
@app.get("/api/health")
async def health():
    return {"ok": True, "version": __version__, "boot_id": svc.hub.boot_id}


@app.get("/api/capabilities")
async def capabilities():
    ok, version = svc.compiler.is_available()
    ffmpeg = find_ffmpeg()
    return {
        "version": __version__,
        "boot_id": svc.hub.boot_id,
        "slang": {"available": ok, "version": version if ok else None, "message": None if ok else version, "path": find_slangc()},
        "ffmpeg": {"available": bool(ffmpeg), "path": ffmpeg, "ffprobe": bool(find_ffprobe(None, ffmpeg))},
        "hot_reload": svc.hub.status(),
        "formats": [f.model_dump() for f in list_formats()],
        "limits": {"max_upload_mb": settings.export.max_upload_mb, "preview_max_dimension": settings.export.preview_max_dimension},
        "mcp": {"enabled": mcp_holder.app is not None, "path": settings.mcp.mount_path},
    }


@app.get("/api/formats")
async def formats():
    return {"formats": [f.model_dump() for f in list_formats()]}


@app.get("/api/hot-reload/status")
async def hot_reload_status():
    return svc.hub.status()


@app.get("/api/gpu")
async def gpu():
    return await run_in_threadpool(tk.gpu_status, 10.0)


# --------------------------------------------------------------------------------------- шейдеры --
class CompileRequest(BaseModel):
    source: str
    language: ShaderLanguage = ShaderLanguage.SLANG
    entry_point: Optional[str] = None


class SaveShaderRequest(BaseModel):
    name: str
    source: str
    language: Optional[ShaderLanguage] = None
    overwrite: bool = True


@app.get("/api/shaders")
async def list_shaders():
    return {"shaders": await run_in_threadpool(svc.engine.list_shaders)}


@app.get("/api/shaders/{name}")
async def get_shader(name: str):
    def work():
        source = svc.engine.read_shader(name)
        result = svc.compiler.compile(source, language=language_for_name(name), filename_hint=Path(name).stem)
        return {"name": Path(name).name, "language": language_for_name(name).value, "source": source, "compile_result": result.model_dump()}

    try:
        return await run_in_threadpool(work)
    except PipelineError as exc:
        raise HTTPException(404, str(exc)) from exc


@app.post("/api/shaders/compile")
async def compile_shader(req: CompileRequest):
    result = await run_in_threadpool(svc.compiler.compile, req.source, req.language, req.entry_point)
    return result.model_dump()


@app.post("/api/shaders/save")
async def save_shader(req: SaveShaderRequest):
    """Сохраняет файл всегда (как редактор), даже если шейдер пока не компилируется; возвращает результат компиляции."""

    def work():
        lang = req.language.value if req.language else ("glsl" if Path(req.name).suffix.lower() in (".glsl", ".frag", ".fs") else "slang")
        fname = tk._shader_filename(req.name, lang)
        path = svc.engine.shader_path(fname)
        existed = path.exists()
        if existed and not req.overwrite:
            raise HTTPException(409, f"Файл «{fname}» уже существует.")
        tk._atomic_write(path, req.source)
        svc.hub.notify_shader(fname, req.source, force=True, origin="ui")
        result = svc.compiler.compile(req.source, language=language_for_name(fname), filename_hint=Path(fname).stem)
        return {"saved": True, "created": not existed, "name": fname, "compile_result": result.model_dump()}

    return await run_in_threadpool(work)


@app.post("/api/shaders/upload")
async def upload_shaders(files: list[UploadFile] = File(...)):
    """Загрузка файлов .slang/.glsl перетаскиванием."""
    saved: list[dict[str, Any]] = []
    errors: list[str] = []
    for f in files:
        name = Path(f.filename or "shader.slang").name
        if classify_by_name(name) != "shader":
            errors.append(f"«{name}»: не файл шейдера (.slang / .glsl).")
            continue
        raw = await f.read()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("utf-8", errors="replace")
        path = svc.engine.shader_path(tk._shader_filename(name))
        final = path.name
        if path.exists():  # не затираем чужой файл молча
            stem, suffix = path.stem, path.suffix
            n = 1
            while (svc.engine.shaders_dir / f"{stem}_{n}{suffix}").exists():
                n += 1
            final = f"{stem}_{n}{suffix}"
            path = svc.engine.shaders_dir / final
        await run_in_threadpool(tk._atomic_write, path, text)
        svc.hub.notify_shader(final, text, force=True, origin="ui")
        saved.append({"name": final, "language": language_for_name(final).value})
    return {"saved": saved, "errors": errors}


@app.delete("/api/shaders/{name}")
async def delete_shader(name: str):
    try:
        path = svc.engine.shader_path(name)
    except PipelineError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not path.is_file():
        raise HTTPException(404, f"Шейдер «{name}» не найден.")
    path.unlink()
    svc.hub.handle_shader_removed(path)
    return {"deleted": True, "name": path.name}


@app.get("/api/templates")
async def templates():
    return {"templates": get_templates()}


# ------------------------------------------------------------------------------------------ медиа --
_CHUNK = 1024 * 1024


@app.post("/api/media/upload")
async def upload_media(file: UploadFile = File(...)):
    """Загрузка изображения/видео. Тип определяется по СОДЕРЖИМОМУ файла (а не по расширению)."""
    original = Path(file.filename or "media.bin").name
    stored = f"{uuid.uuid4().hex[:8]}_{safe_stem(original, 'media')}{Path(original).suffix.lower()}"
    dest = settings.uploads_dir / stored
    limit = settings.export.max_upload_mb * 1024 * 1024
    size = 0
    try:
        with dest.open("wb") as out:
            while chunk := await file.read(_CHUNK):
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, f"Файл больше лимита {settings.export.max_upload_mb} МБ.")
                out.write(chunk)
    except HTTPException:
        dest.unlink(missing_ok=True)
        raise
    info = await run_in_threadpool(probe_media, dest)
    if info.kind == "unknown":
        dest.unlink(missing_ok=True)
        raise HTTPException(415, f"«{original}»: {info.note or 'неподдерживаемый формат файла'}.")
    return {
        "path": str(dest),
        "name": original,
        "stored_name": stored,
        "url": f"/uploads/{stored}",
        "kind": info.kind,
        "info": info.model_dump(),
        "needs_proxy": not info.browser_playable,
    }


@app.get("/api/media/testcard")
async def media_testcard(w: int = 1280, h: int = 720, variant: str = "colorbars"):
    if variant not in VARIANTS:
        raise HTTPException(400, f"variant должен быть одним из: {', '.join(VARIANTS)}")
    w, h = max(16, min(w, 4096)), max(16, min(h, 4096))
    png = await run_in_threadpool(testcard_png, w, h, variant)
    return Response(png, media_type="image/png", headers={"Cache-Control": "public, max-age=3600"})


class ProxyRequest(BaseModel):
    path: str


@app.post("/api/media/proxy")
async def media_proxy(req: ProxyRequest):
    """Создаёт браузер-совместимую копию для окна предпросмотра (ProRes, HEVC, TIFF, GIF …)."""

    def work():
        path = svc.engine.resolve_input_path(req.path)
        info = probe_media(path)
        if info.kind == "unknown":
            raise PipelineError(info.note or "Неподдерживаемый формат")
        out = ensure_proxy(path, info, settings.cache_dir / "proxy")
        return {"url": f"/proxy/{out.name}", "kind": info.kind, "info": info.model_dump()}

    return await run_in_threadpool(work)


@app.get("/api/media/info")
async def media_info(path: str):
    p = await run_in_threadpool(svc.engine.resolve_input_path, path)
    return (await run_in_threadpool(probe_media, p)).model_dump()


@app.get("/api/media/filmstrip")
async def media_filmstrip(path: str, count: int = 24, height: int = 54):
    """Лента миниатюр для клипов таймлайна: ``count`` кадров одной JPEG-картинкой (у фото — одна плитка).

    Размеры плитки и их число отдаются в заголовках — по ним UI нарезает ленту на участки клипов.
    """

    def work():
        p = svc.engine.resolve_input_path(path)
        info = probe_media(p)
        if info.kind == "unknown":
            raise PipelineError(info.note or "Неподдерживаемый формат")
        return build_filmstrip(p, info, settings.cache_dir / "filmstrip", count=count, height=height)

    try:
        out, tiles, tile_w = await run_in_threadpool(work)
    except PipelineError as exc:
        raise HTTPException(400, str(exc)) from exc
    headers = {"Cache-Control": "public, max-age=3600", "X-Filmstrip-Count": str(tiles), "X-Filmstrip-Tile-Width": str(tile_w)}
    return FileResponse(out, media_type="image/jpeg", headers=headers)


@app.get("/api/media/list")
async def media_list(limit: int = 30):
    files = sorted((p for p in settings.uploads_dir.iterdir() if p.is_file() and not p.name.startswith(".")), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
    return {"files": [{"stored_name": p.name, "name": p.name.split("_", 1)[-1], "path": str(p), "url": f"/uploads/{p.name}", "size_bytes": p.stat().st_size, "kind": classify_by_name(p.name)} for p in files]}


@app.delete("/api/media/{stored_name}")
async def media_delete(stored_name: str):
    p = settings.uploads_dir / Path(stored_name).name
    if not p.is_file():
        raise HTTPException(404, "Файл не найден")
    p.unlink()
    return {"deleted": True}


# ------------------------------------------------------------------------------------------ задания --
@app.post("/api/jobs")
async def create_job(spec: PipelineSpec):
    check = await run_in_threadpool(svc.engine.validate, spec)
    if not check["valid"]:
        raise HTTPException(422, {"errors": check["errors"], "warnings": check["warnings"]})
    return svc.jobs.submit(spec)


@app.get("/api/jobs")
async def list_jobs():
    return {"jobs": svc.jobs.list()}


@app.get("/api/jobs/{job_id}")
async def get_job(job_id: str):
    job = svc.jobs.get(job_id)
    if job is None:
        raise HTTPException(404, "Задание не найдено")
    return job


@app.post("/api/jobs/{job_id}/cancel")
async def cancel_job(job_id: str):
    return {"cancelled": svc.jobs.cancel(job_id)}


@app.post("/api/pipeline/execute", response_model=PipelineResult)
async def execute_pipeline(spec: PipelineSpec):
    """Синхронное выполнение (для скриптов). Для UI используйте /api/jobs."""
    return await run_in_threadpool(svc.engine.execute, spec)


@app.post("/api/pipeline/validate")
async def validate_pipeline(spec: PipelineSpec):
    return await run_in_threadpool(svc.engine.validate, spec)


@app.post("/api/pipeline/timeline")
async def describe_timeline(spec: PipelineSpec):
    """Сводка таймлайна: слои, клипы с позициями и диапазонами, общая длительность и размер результата."""
    return await run_in_threadpool(svc.engine.describe_timeline, spec)


@app.post("/api/pipeline/preview")
async def server_preview(
    spec: PipelineSpec, time_sec: Optional[float] = None, max_dim: int = 1024, compare: bool = False, clip: Optional[str] = None
):
    """Один кадр, отрисованный серверным рендерером (ModernGL) — «эталон» для сверки с превью в браузере.

    Таймлайн: ``time_sec`` — позиция на таймлайне (кадр собирается из всех слоёв); с ``clip`` — только этот клип,
    а ``time_sec`` отсчитывается от его начала.
    """
    try:
        png, meta = await run_in_threadpool(svc.jobs.run_preview, svc.engine.render_preview, spec, time_sec, max_dim, compare, clip)
    except PipelineError as exc:
        raise HTTPException(400, str(exc)) from exc
    return Response(png, media_type="image/png", headers={"X-JClarity-Meta": json.dumps(meta, ensure_ascii=True)})


# ----------------------------------------------------------------------------------------- результаты --
@app.get("/api/outputs")
async def outputs(limit: int = 100):
    return await run_in_threadpool(tk.list_outputs, limit)


@app.get("/api/outputs/{name}/download")
async def output_download(name: str):
    p = settings.outputs_dir / Path(name).name
    if not p.is_file():
        raise HTTPException(404, "Файл не найден")
    return FileResponse(p, filename=p.name, media_type=mimetypes.guess_type(p.name)[0] or "application/octet-stream")


@app.delete("/api/outputs/{name}")
async def output_delete(name: str):
    p = settings.outputs_dir / Path(name).name
    if not p.is_file():
        raise HTTPException(404, "Файл не найден")
    p.unlink()
    return {"deleted": True}


# ------------------------------------------------------------------------------------------ пайплайны --
@app.get("/api/pipelines")
async def pipelines():
    return {"pipelines": svc.store.list()}


@app.get("/api/pipelines/{name}")
async def pipeline_get(name: str):
    try:
        return svc.store.load(name)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc


@app.put("/api/pipelines/{name}")
async def pipeline_put(name: str, spec: PipelineSpec):
    try:
        path = svc.store.save(name, spec)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"saved": True, "name": path.stem}


@app.delete("/api/pipelines/{name}")
async def pipeline_delete(name: str):
    return {"deleted": svc.store.delete(name)}


# -------------------------------------------------------------------------------------------- ИИ / MCP --
@app.get("/api/ai/capabilities")
async def ai_capabilities():
    return orchestrator.inspect_capabilities()


@app.get("/api/ai/tools")
async def ai_tools():
    return {"tools": get_ai_tools_schema()}


@app.post("/api/ai/pipeline/validate")
async def ai_validate(spec: PipelineSpec):
    return await run_in_threadpool(orchestrator.validate_pipeline, spec)


@app.post("/api/ai/pipeline/execute", response_model=PipelineResult)
async def ai_execute(spec: PipelineSpec):
    return await run_in_threadpool(orchestrator.execute_pipeline, spec)


@app.post("/api/ai/tools/{name}")
async def ai_call_tool(name: str, arguments: dict[str, Any] | None = None):
    """Универсальный вызов любого инструмента (то же, что делает MCP)."""
    return await run_in_threadpool(tk.call_tool, name, arguments or {})


@app.get("/api/mcp/info")
async def mcp_info(request: Request):
    base = str(request.base_url).rstrip("/")
    py = sys.executable
    root = str(settings.root_dir)
    stdio = {"mcpServers": {"jclarity": {"command": py, "args": ["-m", "jclarity.mcp_server"], "cwd": root, "env": {"JCLARITY_ROOT": root}}}}
    http_url = f"{base}{settings.mcp.mount_path}" if settings.mcp.enabled else None
    return {
        "enabled": mcp_holder.app is not None,
        "http_url": http_url,
        "stdio_config": stdio,
        "http_config": {"mcpServers": {"jclarity": {"url": http_url}}} if http_url else None,
        "claude_code_command": f'claude mcp add jclarity --env JCLARITY_ROOT="{root}" -- "{py}" -m jclarity.mcp_server',
        "tools": [{"name": s.name, "description": s.description.split("\n\n")[0], "read_only": s.read_only} for s in tk.TOOLS.values()],
        "write_enabled": settings.mcp.allow_write,
    }


# ---------------------------------------------------------------------------------------- WebSocket --
@app.websocket("/ws/events")
async def ws_events(ws: WebSocket):
    await svc.hub.connect(ws)
    try:
        while True:
            msg = await ws.receive_text()
            if msg == "ping":
                await ws.send_json({"event": "pong"})
    except WebSocketDisconnect:
        pass
    finally:
        svc.hub.disconnect(ws)


@app.websocket("/ws/hot-reload")
async def ws_hot_reload(ws: WebSocket):  # совместимость с версией 0.1
    await ws_events(ws)


# ------------------------------------------------------------------------------------------- статика --
app.mount("/static", StaticFiles(directory=settings.static_dir), name="static")
app.mount("/uploads", StaticFiles(directory=settings.uploads_dir), name="uploads")
app.mount("/outputs", StaticFiles(directory=settings.outputs_dir), name="outputs")
app.mount("/proxy", StaticFiles(directory=settings.cache_dir / "proxy"), name="proxy")

# MCP (Streamable HTTP) монтируется последним: путь внутри приложения уже содержит /mcp.
if settings.mcp.enabled:
    app.mount("/", _McpProxy(), name="mcp")
