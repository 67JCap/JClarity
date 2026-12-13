"""Единый реестр инструментов для ИИ-агентов.

Каждая функция помечена ``@tool`` и описана типами (``Annotated[..., Field(description=...)]``).
Из этого реестра автоматически строятся:

* **MCP-сервер** (``jclarity.mcp_server``) — инструменты для Claude Desktop, Cursor, Cline и др.;
* **OpenAI-совместимая схема** (``/api/ai/tools``) для function calling;
* **REST-вызов** ``POST /api/ai/tools/{name}`` — единый способ вызвать любой инструмент по HTTP.

Здесь нет ``from __future__ import annotations``: схемы строятся из реальных аннотаций.
"""

import base64
import inspect
import os
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Callable, Literal, Optional

from pydantic import Field, create_model

from jclarity import __version__
from jclarity.ai.guide import AUTHORING_GUIDE
from jclarity.compiler import ShaderLanguage, language_for_name
from jclarity.compiler.models import CompileResult
from jclarity.media.formats import list_formats
from jclarity.media.probe import probe_media
from jclarity.pipeline import timeline as tl
from jclarity.pipeline.engine import PipelineError
from jclarity.pipeline.models import InputKind, MediaInput, PipelineSpec, ShaderPassSpec
from jclarity.pipeline.nodes import NodeRegistry
from jclarity.services import get_services
from jclarity.tools_locator import find_ffmpeg, find_ffprobe, find_slangc


class ToolkitError(Exception):
    """Ошибка выполнения инструмента (понятное сообщение для агента/пользователя)."""


@dataclass
class ToolSpec:
    name: str
    fn: Callable[..., dict[str, Any]]
    description: str
    read_only: bool = False
    destructive: bool = False
    idempotent: bool = False
    returns_image: bool = False
    writes: bool = False  # изменяет файлы шейдеров/пайплайнов → подчиняется mcp.allow_write


TOOLS: dict[str, ToolSpec] = {}


def tool(*, read_only: bool = False, destructive: bool = False, idempotent: bool = False,
         returns_image: bool = False, writes: bool = False):
    def deco(fn: Callable[..., dict[str, Any]]):
        doc = inspect.getdoc(fn) or ""
        TOOLS[fn.__name__] = ToolSpec(
            name=fn.__name__, fn=fn, description=doc, read_only=read_only, destructive=destructive,
            idempotent=idempotent, returns_image=returns_image, writes=writes,
        )
        return fn

    return deco


# ------------------------------------------------------------------------ типы параметров --
ShaderName = Annotated[str, Field(description="Shader file name inside the shaders/ folder, e.g. 'film_grade.slang'.")]
Source = Annotated[str, Field(description="Full shader source code.")]
Lang = Annotated[Literal["slang", "glsl"], Field(description="Shader language: 'slang' (default) or 'glsl' (compiled through Slang; Shadertoy mainImage is supported).")]
PreviewSize = Annotated[int, Field(ge=64, le=2048, description="Longest side of the returned preview image in pixels.")]


# ------------------------------------------------------------------------------- helpers --
def _svc():
    return get_services()


def _check_write() -> None:
    if not _svc().settings.mcp.allow_write:
        raise ToolkitError("Изменение файлов отключено (jclarity.toml → [mcp] allow_write = false).")


def _diag_dicts(result: CompileResult, limit: int = 30) -> list[dict[str, Any]]:
    return [d.model_dump(exclude_defaults=False) for d in result.diagnostics[:limit]]


def compile_summary(result: CompileResult, include_glsl: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {
        "success": result.success,
        "language": result.language.value,
        "mode": result.mode,
        "entry_point": result.entry_point,
        "compile_time_ms": result.compile_time_ms,
        "cache_hit": result.cache_hit,
        "slangc_version": result.slangc_version,
        "error_count": len(result.errors),
        "diagnostics": _diag_dicts(result),
        "parameters": [u.model_dump() for u in result.uniforms],
        "notes": result.notes,
    }
    if include_glsl and result.success:
        out["webgl2_source"] = result.webgl2_source
    return out


def _shader_filename(name: str, language: Optional[str] = None) -> str:
    clean = Path(name.replace("\\", "/")).name
    if not Path(clean).suffix:
        clean += ".glsl" if language == "glsl" else ".slang"
    return clean


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".jc_", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


_gpu_cache: dict[str, Any] = {"t": 0.0, "v": None}
_gpu_lock = threading.Lock()


def _probe_gpu() -> dict[str, Any]:
    from jclarity.media.gpu_renderer import GpuUnavailableError, create_gl_context

    try:
        ctx = create_gl_context()
        try:
            return {"available": True, "renderer": ctx.info.get("GL_RENDERER"), "version": ctx.info.get("GL_VERSION"), "error": None}
        finally:
            ctx.release()
    except (GpuUnavailableError, Exception) as exc:  # noqa: BLE001
        return {"available": False, "renderer": None, "version": None, "error": str(exc)}


def gpu_status(max_age: float = 60.0) -> dict[str, Any]:
    with _gpu_lock:
        if _gpu_cache["v"] is not None and time.time() - _gpu_cache["t"] < max_age:
            return _gpu_cache["v"]
    value = _svc().jobs.run_preview(_probe_gpu)
    with _gpu_lock:
        _gpu_cache.update(t=time.time(), v=value)
    return value


# ------------------------------------------------------------------------------- инструменты --
@tool(read_only=True, idempotent=True)
def inspect_capabilities() -> dict[str, Any]:
    """Check the JClarity environment: Slang compiler, FFmpeg, GPU renderer, available export formats, shaders and saved pipelines. Call this first."""
    svc = _svc()
    ok, version = svc.compiler.is_available()
    ffmpeg, ffprobe = find_ffmpeg(), None
    ffprobe = find_ffprobe(None, ffmpeg)
    return {
        "version": __version__,
        "slang": {"available": ok, "version": version if ok else None, "path": find_slangc(), "message": None if ok else version},
        "ffmpeg": {"available": bool(ffmpeg), "path": ffmpeg},
        "ffprobe": {"available": bool(ffprobe), "path": ffprobe},
        "gpu": gpu_status(),
        "export_formats": [
            {"id": f.id, "label": f.label, "category": f.category, "available": f.available, "reason": f.unavailable_reason or None}
            for f in list_formats()
        ],
        "input_kinds": [k.value for k in InputKind],
        "shaders": [s["name"] for s in svc.engine.list_shaders()],
        "pipelines": [p["name"] for p in svc.store.list()],
        "builtin_uniforms": {
            "u_input_tex": "Sampler2D — previous pass output",
            "u_source_tex": "Sampler2D — original frame",
            "u_time": "float seconds",
            "u_frame": "int frame index",
            "u_resolution": "float2 pixels",
            "u_mouse": "float4",
        },
        "node_types": NodeRegistry.describe(),
        "workspace": {
            "shaders": str(svc.settings.shaders_dir),
            "outputs": str(svc.settings.outputs_dir),
            "uploads": str(svc.settings.uploads_dir),
        },
        "hot_reload": svc.hub.status(),
        "write_enabled": svc.settings.mcp.allow_write,
    }


@tool(read_only=True, idempotent=True)
def get_authoring_guide() -> dict[str, Any]:
    """Return the JClarity shader authoring guide (uniform contract, @param annotations, coordinate conventions, limitations, recommended workflow). Read it before writing shaders."""
    return {"guide": AUTHORING_GUIDE}


@tool(read_only=True, idempotent=True)
def list_shaders() -> dict[str, Any]:
    """List shader files in the shaders/ folder with language, description and @param parameters."""
    shaders = _svc().engine.list_shaders()
    return {"count": len(shaders), "shaders": shaders}


@tool(read_only=True, idempotent=True)
def read_shader(
    name: ShaderName,
    include_compile: Annotated[bool, Field(description="Also compile the shader and include diagnostics and parameters.")] = False,
) -> dict[str, Any]:
    """Read the source code of a shader file (optionally with its compile result)."""
    svc = _svc()
    try:
        source = svc.engine.read_shader(name)
    except PipelineError as exc:
        raise ToolkitError(str(exc)) from exc
    out: dict[str, Any] = {"name": Path(name).name, "language": language_for_name(name).value, "source": source}
    if include_compile:
        out["compile"] = compile_summary(svc.compiler.compile(source, language=language_for_name(name)))
    return out


@tool(read_only=True, idempotent=True)
def compile_shader(
    source: Source,
    language: Lang = "slang",
    entry_point: Annotated[Optional[str], Field(description="Entry point name (Slang). Auto-detected from [shader(\"fragment\")] when omitted.")] = None,
    include_glsl: Annotated[bool, Field(description="Include the final WebGL2 GLSL in the result (useful for debugging).")] = False,
) -> dict[str, Any]:
    """Compile shader source through Slang WITHOUT saving it. Returns success, precise diagnostics (1-based line/column in your source) and the detected @param parameters. Use it to fix errors before saving."""
    result = _svc().compiler.compile(source, language=ShaderLanguage(language), entry_point=entry_point)
    return compile_summary(result, include_glsl=include_glsl)


@tool(writes=True, idempotent=True)
def save_shader(
    name: Annotated[str, Field(description="File name, e.g. 'warm_glow.slang' or 'warm_glow.glsl'. The extension is added if missing.")],
    source: Source,
    overwrite: Annotated[bool, Field(description="Allow replacing an existing file.")] = True,
    force: Annotated[bool, Field(description="Save even when compilation fails (not recommended).")] = False,
) -> dict[str, Any]:
    """Validate a shader through Slang and save it into shaders/. Any open browser tab hot-reloads it instantly. Refuses to save code that does not compile unless force=true."""
    _check_write()
    svc = _svc()
    language = "glsl" if Path(name).suffix.lower() in (".glsl", ".frag", ".fs") else "slang"
    fname = _shader_filename(name, language)
    try:
        path = svc.engine.shader_path(fname)
    except PipelineError as exc:
        raise ToolkitError(str(exc)) from exc
    existed = path.exists()
    if existed and not overwrite:
        raise ToolkitError(f"Файл «{fname}» уже существует (overwrite=false).")
    result = svc.compiler.compile(source, language=language_for_name(fname))
    if not result.success and not force:
        return {"saved": False, "name": fname, **compile_summary(result)}
    _atomic_write(path, source)
    svc.hub.notify_shader(fname, source, force=True, origin="api")
    return {"saved": True, "created": not existed, "name": fname, "path": str(path), **compile_summary(result)}


@tool(writes=True, destructive=True)
def delete_shader(name: ShaderName) -> dict[str, Any]:
    """Delete a shader file from shaders/."""
    _check_write()
    svc = _svc()
    try:
        path = svc.engine.shader_path(name)
    except PipelineError as exc:
        raise ToolkitError(str(exc)) from exc
    if not path.is_file():
        raise ToolkitError(f"Шейдер «{name}» не найден.")
    path.unlink()
    svc.hub.handle_shader_removed(path)
    return {"deleted": True, "name": path.name}


@tool(read_only=True, idempotent=True)
def list_export_formats() -> dict[str, Any]:
    """List export formats (PNG, JPEG, WebP, TIFF, BMP, GIF, APNG, animated WebP, MP4 H.264/H.265, MOV ProRes, WebM VP9, MKV FFV1, PNG sequence) and whether each is available with the installed FFmpeg."""
    return {"formats": [f.model_dump() for f in list_formats()]}


@tool(read_only=True, idempotent=True)
def inspect_media(path: Annotated[str, Field(description="Absolute path or a file name from workspace/uploads.")]) -> dict[str, Any]:
    """Detect whether a file is an image or a video (by content, not extension) and read its size, fps, duration, codecs and audio."""
    svc = _svc()
    try:
        p = svc.engine.resolve_input_path(path)
    except PipelineError as exc:
        raise ToolkitError(str(exc)) from exc
    return probe_media(p).model_dump()


@tool(read_only=True, idempotent=True)
def validate_pipeline(pipeline: PipelineSpec) -> dict[str, Any]:
    """Validate a pipeline without rendering: compile every pass (per clip too), check every input file, clip overlaps on a layer and the export format. Returns errors and warnings; for timelines also the resolved clips with their positions."""
    return _svc().engine.validate(pipeline)


@tool(read_only=True, idempotent=True)
def inspect_timeline(pipeline: PipelineSpec) -> dict[str, Any]:
    """Describe the timeline of a pipeline: layers (bottom to top) with their clips, each clip's position, duration and source range, the total duration/frames, the output size and fps, and any problems (missing files, overlaps on a layer). Works for classic single-input pipelines too (one clip)."""
    return _svc().engine.describe_timeline(pipeline)


@tool(read_only=True, idempotent=True)
def split_clip(
    pipeline: PipelineSpec,
    at_sec: Annotated[float, Field(ge=0, description="Timeline position (seconds) where to cut.")],
    clip_id: Annotated[Optional[str], Field(description="Clip to cut. Omit to cut every clip that is under at_sec (on any layer).")] = None,
) -> dict[str, Any]:
    """Basic cutting: split clip(s) of a timeline into two at a timeline position. Both halves share the source and keep an independent copy of the clip's shader chain; the picture and sound do not change. Returns the edited pipeline JSON — nothing is saved or rendered. A classic single-input pipeline is converted into a one-clip timeline first."""
    svc = _svc()
    spec = pipeline.model_copy(deep=True)
    if not spec.clips:  # классический конвейер → таймлайн из одного клипа; его проходы остаются проходами клипа
        spec.clips, spec.passes = spec.timeline(), []
    warnings: list[str] = []
    errors: list[str] = []
    plans = svc.engine.plan_timeline(spec, warnings, errors, single_frame=False)
    if errors:
        raise ToolkitError("; ".join(errors))
    targets = [
        p for p in plans
        if (clip_id is None or p.spec.id == clip_id)
        and p.offset + tl.MIN_CLIP_SEC <= at_sec <= p.end - tl.MIN_CLIP_SEC
    ]
    if not targets:
        known = ", ".join(f"«{p.spec.id}» [{p.offset:.2f}–{p.end:.2f} с]" for p in plans)
        what = f"клип «{clip_id}»" if clip_id else "ни одного клипа"
        raise ToolkitError(f"На позиции {at_sec:.3f} с нельзя разрезать {what}: точка должна лежать внутри клипа, не ближе {tl.MIN_CLIP_SEC} с к краю. Клипы: {known}.")
    ids = {c.id for c in spec.clips}
    cuts: list[dict[str, Any]] = []
    for p in targets:
        new_id = tl.unique_id(ids, p.spec.id)
        ids.add(new_id)
        first, second = tl.split_clip(p.spec, at_sec - p.offset, kind=p.kind, duration=p.duration, new_id=new_id, offset=p.offset)
        at = next(i for i, c in enumerate(spec.clips) if c.id == p.spec.id)
        spec.clips[at : at + 1] = [first, second]
        cuts.append({"clip": first.id, "new_clip": second.id, "at_sec": round(at_sec, 4), "layer": p.layer.id})
    return {"cuts": cuts, "pipeline": spec.model_dump(mode="json", exclude_none=True)}


def _preview(spec: PipelineSpec, time_sec: Optional[float], max_size: int, compare: bool, clip: Optional[str] = None) -> dict[str, Any]:
    svc = _svc()
    try:
        png, meta = svc.jobs.run_preview(svc.engine.render_preview, spec, time_sec, max_size, compare, clip)
    except Exception as exc:  # noqa: BLE001
        raise ToolkitError(str(exc)) from exc
    return {"ok": True, **meta, "image_png_base64": base64.b64encode(png).decode("ascii")}


@tool(read_only=True, returns_image=True)
def render_preview(
    pipeline: PipelineSpec,
    time_sec: Annotated[Optional[float], Field(description="Classic pipeline: position in the source (seconds), defaults to input.start_sec. Timeline: position on the timeline (all layers are composited); with `clip` — seconds from the start of that clip.")] = None,
    max_size: PreviewSize = 768,
    compare: Annotated[bool, Field(description="Return 'original | result' side by side.")] = True,
    clip: Annotated[Optional[str], Field(description="Timeline only: render just this clip (id) with its own chain, ignoring the other layers.")] = None,
) -> dict[str, Any]:
    """Render ONE frame of a whole pipeline on the GPU and return it as a PNG image so you can see the result. Same renderer as the export. For a timeline the frame is composited from every layer at that moment."""
    return _preview(pipeline, time_sec, max_size, compare, clip)


@tool(read_only=True, returns_image=True)
def preview_shader(
    shader: Annotated[Optional[str], Field(description="Name of a saved shader file. Omit when passing 'source'.")] = None,
    source: Annotated[Optional[str], Field(description="Inline shader source to try without saving.")] = None,
    language: Annotated[Optional[Literal["slang", "glsl"]], Field(description="Language of the inline source.")] = None,
    params: Annotated[Optional[dict[str, Any]], Field(description="Uniform values, e.g. {\"u_gain\": 1.4, \"u_tint\": [1, 0.8, 0.6]}. Missing ones use @param defaults.")] = None,
    input_path: Annotated[Optional[str], Field(description="Image/video file to process. Omit to use the built-in test card.")] = None,
    time_sec: Annotated[float, Field(ge=0, description="Time position in seconds (video frame / u_time).")] = 0.0,
    max_size: PreviewSize = 768,
    compare: Annotated[bool, Field(description="Return 'original | result' side by side.")] = True,
) -> dict[str, Any]:
    """Quickly try ONE shader (saved or inline) on an image/video frame or the built-in test card and get a PNG back. The fastest way to check what your shader looks like."""
    if not shader and not source:
        raise ToolkitError("Укажите shader (имя файла) или source (код шейдера).")
    p = ShaderPassSpec(id="p1", shader_name=shader or "", source=source, language=ShaderLanguage(language) if language else None, params=params or {})
    spec = PipelineSpec(
        name="preview",
        input=MediaInput(kind=InputKind.AUTO if input_path else InputKind.PROCEDURAL, path=input_path),
        passes=[p],
    )
    return _preview(spec, time_sec, max_size, compare)


def _job_dict(job) -> dict[str, Any]:
    d: dict[str, Any] = {
        "job_id": job.id, "status": job.status.value, "progress": round(job.progress, 3), "message": job.message,
        "frames_done": job.frames_done, "frames_total": job.frames_total, "eta_sec": job.eta_sec,
    }
    if job.clips_total:
        d.update({"clip_index": job.clip_index, "clips_total": job.clips_total, "clip_name": job.clip_name})
    if job.result is not None:
        d["result"] = job.result.model_dump(exclude_none=True)
    return d


@tool()
def run_pipeline(
    pipeline: PipelineSpec,
    wait: Annotated[bool, Field(description="Wait for completion (default). If false, returns a job_id immediately — poll with get_job.")] = True,
    timeout_sec: Annotated[float, Field(ge=1, le=7200, description="Maximum time to wait when wait=true. The job keeps running afterwards.")] = 300.0,
) -> dict[str, Any]:
    """Run a pipeline (shader passes over an image/video/test card, or a layered timeline of clips) and export the result to the chosen format. Timeline: export.timeline_mode='joined' renders all layers into ONE file, 'separate' writes one file per clip (result.files / result.clips). Results go to workspace/outputs."""
    svc = _svc()
    check = svc.engine.validate(pipeline)
    if not check["valid"]:
        return {"started": False, "errors": check["errors"], "warnings": check["warnings"]}
    job = svc.jobs.submit(pipeline)
    if wait:
        job = svc.jobs.wait(job.id, timeout_sec) or job
    return {"started": True, **_job_dict(job)}


@tool(read_only=True)
def get_job(job_id: Annotated[str, Field(description="Job id returned by run_pipeline.")]) -> dict[str, Any]:
    """Get the status, progress and result of an export job."""
    job = _svc().jobs.get(job_id)
    if job is None:
        raise ToolkitError(f"Задание «{job_id}» не найдено.")
    return _job_dict(job)


@tool(destructive=True)
def cancel_job(job_id: Annotated[str, Field(description="Job id to cancel.")]) -> dict[str, Any]:
    """Cancel a running or queued export job (the partial output file is removed)."""
    return {"cancelled": _svc().jobs.cancel(job_id), "job_id": job_id}


@tool(read_only=True)
def list_jobs() -> dict[str, Any]:
    """List recent export jobs (newest first)."""
    return {"jobs": [_job_dict(j) for j in _svc().jobs.list()[:30]]}


@tool(read_only=True)
def list_outputs(limit: Annotated[int, Field(ge=1, le=500, description="Maximum number of files.")] = 50) -> dict[str, Any]:
    """List exported files in workspace/outputs (newest first)."""
    out_dir = _svc().settings.outputs_dir
    files = []
    if out_dir.is_dir():
        for p in sorted((x for x in out_dir.iterdir() if x.is_file() and not x.name.startswith(".")), key=lambda x: x.stat().st_mtime, reverse=True)[:limit]:
            st = p.stat()
            files.append({"name": p.name, "path": str(p), "size_bytes": st.st_size, "modified": st.st_mtime})
    return {"directory": str(out_dir), "files": files}


@tool(read_only=True, idempotent=True)
def list_pipelines() -> dict[str, Any]:
    """List saved pipelines (JSON files in pipelines/)."""
    return {"pipelines": _svc().store.list()}


@tool(read_only=True, idempotent=True)
def load_pipeline(name: Annotated[str, Field(description="Saved pipeline name (without .json).")]) -> dict[str, Any]:
    """Load a saved pipeline as JSON that can be passed to run_pipeline / render_preview."""
    try:
        return {"name": name, "pipeline": _svc().store.load(name).model_dump(mode="json", exclude_none=True)}
    except (FileNotFoundError, ValueError) as exc:
        raise ToolkitError(str(exc)) from exc


@tool(writes=True, idempotent=True)
def save_pipeline(name: Annotated[str, Field(description="Name to save under (without .json).")], pipeline: PipelineSpec) -> dict[str, Any]:
    """Save a pipeline into pipelines/ so it can be reused from the UI or later calls."""
    _check_write()
    try:
        path = _svc().store.save(name, pipeline)
    except ValueError as exc:
        raise ToolkitError(str(exc)) from exc
    return {"saved": True, "name": path.stem, "path": str(path)}


@tool(writes=True, destructive=True)
def delete_pipeline(name: Annotated[str, Field(description="Saved pipeline name.")]) -> dict[str, Any]:
    """Delete a saved pipeline."""
    _check_write()
    return {"deleted": _svc().store.delete(name), "name": name}


# --------------------------------------------------------------------- схемы и REST-вызов --
def args_model(spec: ToolSpec):
    """Pydantic-модель аргументов инструмента (из сигнатуры и Annotated-описаний)."""
    sig = inspect.signature(spec.fn)
    import typing

    hints = typing.get_type_hints(spec.fn, include_extras=True)
    fields: dict[str, Any] = {}
    for pname, p in sig.parameters.items():
        ann = hints.get(pname, Any)
        default = ... if p.default is inspect.Parameter.empty else p.default
        fields[pname] = (ann, default)
    return create_model(f"{spec.name}_args", **fields)


def openai_schema(prefix: str = "jclarity_") -> list[dict[str, Any]]:
    """Описание инструментов в формате OpenAI function calling."""
    out = []
    for spec in TOOLS.values():
        schema = args_model(spec).model_json_schema()
        schema.pop("title", None)
        out.append(
            {
                "type": "function",
                "function": {"name": f"{prefix}{spec.name}", "description": spec.description.split("\n\n")[0], "parameters": schema},
            }
        )
    return out


def call_tool(name: str, arguments: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Вызов инструмента по имени с валидацией аргументов (REST/оркестратор)."""
    key = name.removeprefix("jclarity_")
    spec = TOOLS.get(key)
    if spec is None:
        raise ToolkitError(f"Неизвестный инструмент: {name}")
    model = args_model(spec)
    try:
        parsed = model.model_validate(arguments or {})
    except Exception as exc:  # pydantic.ValidationError
        raise ToolkitError(f"Неверные аргументы для {key}: {exc}") from exc
    kwargs = {k: getattr(parsed, k) for k in model.model_fields}
    return spec.fn(**kwargs)
