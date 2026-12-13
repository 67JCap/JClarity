"""MCP-сервер JClarity (Model Context Protocol).

Даёт ИИ-агентам (Claude Desktop, Cursor, Cline, Continue, Zed, OpenAI Agents SDK и др.) полный цикл
работы с шейдерами: **написать → скомпилировать (Slang) → увидеть результат (картинка) → сохранить →
обработать видео/изображение → экспортировать**.

Транспорты:
* ``stdio`` — клиент сам запускает ``python -m jclarity.mcp_server`` (рекомендуется для десктопных клиентов);
* ``streamable-http`` — отдельный HTTP-сервер или эндпоинт ``/mcp`` внутри веб-приложения JClarity.

Модуль совместим с MCP SDK 1.x (``FastMCP``) и 2.x (``MCPServer``).
"""

from __future__ import annotations

import base64
import functools
import json
from typing import Any

import anyio

from jclarity import __version__
from jclarity.ai.guide import AUTHORING_GUIDE
from jclarity.ai.toolkit import TOOLS, ToolkitError, ToolSpec, inspect_capabilities, list_outputs, list_shaders

try:  # MCP SDK 2.x
    from mcp.server.mcpserver import Image as MCPImage
    from mcp.server.mcpserver import MCPServer as _ServerCls
    from mcp.server.mcpserver.exceptions import ResourceError as _ResourceError
    from mcp.server.mcpserver.exceptions import ToolError as _ToolError

    MCP_API = 2
except ImportError:  # MCP SDK 1.x
    from mcp.server.fastmcp import FastMCP as _ServerCls  # type: ignore[no-redef]
    from mcp.server.fastmcp import Image as MCPImage  # type: ignore[no-redef]
    from mcp.server.fastmcp.exceptions import ResourceError as _ResourceError  # type: ignore[no-redef]
    from mcp.server.fastmcp.exceptions import ToolError as _ToolError  # type: ignore[no-redef]

    MCP_API = 1

try:
    from mcp.types import ToolAnnotations
except ImportError:  # pragma: no cover
    ToolAnnotations = None  # type: ignore[assignment,misc]

INSTRUCTIONS = """\
JClarity is a GPU shader studio: Slang/GLSL shaders are compiled by Slang and applied to images and videos.

Recommended workflow:
1. inspect_capabilities  — check Slang / FFmpeg / GPU and see available export formats.
2. get_authoring_guide   — shader contract: built-in uniforms, @param annotations, UV convention (origin bottom-left).
3. compile_shader        — fix every error diagnostic (1-based line/column in YOUR source).
4. preview_shader / render_preview — you receive a PNG: LOOK at it and iterate (compare=true shows before | after).
5. save_shader           — validated save; open browser tabs hot-reload instantly.
6. run_pipeline          — export to image / video / GIF / ProRes / WebM / PNG sequence (see list_export_formats).

Input files can be passed by absolute path or by file name from workspace/uploads. input.kind='auto' detects image vs video by content.

Timeline: a pipeline may be a layered timeline instead of a single input — `layers` (bottom to top; opacity and blend
normal/add/screen/multiply) and `clips` (media + position on the timeline + trim + the clip's OWN `passes`), with the top-level
`passes` applied to the whole composite. The first clip sets the output size; clips of another size are letterboxed.
Use inspect_timeline to read a timeline, split_clip to cut clips, and run_pipeline with export.timeline_mode = 'joined'
(one file) or 'separate' (one file per clip). The browser studio at / shows and edits the very same timeline.
"""


def _title(name: str) -> str:
    return name.replace("_", " ").capitalize()


def _annotations(spec: ToolSpec):
    if ToolAnnotations is None:
        return None
    return ToolAnnotations(
        title=_title(spec.name),
        readOnlyHint=spec.read_only,
        destructiveHint=spec.destructive if not spec.read_only else False,
        idempotentHint=spec.idempotent,
        openWorldHint=False,
    )


def _wrap(spec: ToolSpec):
    """Асинхронная обёртка: тяжёлая работа — в потоке; для инструментов с картинкой — ImageContent."""
    fn = spec.fn

    if spec.returns_image:

        @functools.wraps(fn)
        async def image_tool(*args: Any, **kwargs: Any):
            try:
                data = await anyio.to_thread.run_sync(functools.partial(fn, *args, **kwargs))
            except ToolkitError as exc:
                raise _ToolError(str(exc)) from exc
            b64 = data.pop("image_png_base64", None)
            blocks: list[Any] = []
            if b64:
                blocks.append(MCPImage(data=base64.b64decode(b64), format="png"))
            blocks.append(json.dumps(data, ensure_ascii=False, indent=2))
            return blocks

        image_tool.__annotations__ = {**fn.__annotations__, "return": list}
        return image_tool

    @functools.wraps(fn)
    async def plain_tool(*args: Any, **kwargs: Any):
        try:
            return await anyio.to_thread.run_sync(functools.partial(fn, *args, **kwargs))
        except ToolkitError as exc:
            raise _ToolError(str(exc)) from exc

    return plain_tool


def create_mcp_server(name: str = "JClarity") -> Any:
    """Создаёт MCP-сервер со всеми инструментами, ресурсами и промптами JClarity."""
    kwargs: dict[str, Any] = {"instructions": INSTRUCTIONS}
    try:
        server = _ServerCls(name, version=__version__, **kwargs)  # type: ignore[call-arg]
    except TypeError:  # старый SDK без параметра version
        server = _ServerCls(name, **kwargs)

    # ---- инструменты --------------------------------------------------------------------------
    for spec in TOOLS.values():
        tool_kwargs: dict[str, Any] = {"name": spec.name, "description": spec.description}
        ann = _annotations(spec)
        if ann is not None:
            tool_kwargs["annotations"] = ann
        if spec.returns_image:
            tool_kwargs["structured_output"] = False
        server.tool(**tool_kwargs)(_wrap(spec))

    # ---- ресурсы ------------------------------------------------------------------------------
    @server.resource("jclarity://guide/shader-authoring", name="shader-authoring-guide", mime_type="text/markdown",
                     description="How to write JClarity shaders: uniform contract, @param annotations, conventions, workflow.")
    def guide_resource() -> str:
        return AUTHORING_GUIDE

    @server.resource("jclarity://capabilities", name="capabilities", mime_type="application/json",
                     description="Slang / FFmpeg / GPU status and available export formats.")
    def capabilities_resource() -> str:
        return json.dumps(inspect_capabilities(), ensure_ascii=False, indent=2, default=str)

    @server.resource("jclarity://shaders", name="shader-list", mime_type="application/json",
                     description="All shader files with their @param parameters.")
    def shaders_resource() -> str:
        return json.dumps(list_shaders(), ensure_ascii=False, indent=2)

    @server.resource("jclarity://shaders/{name}", name="shader-source", mime_type="text/plain",
                     description="Source code of a shader file, e.g. jclarity://shaders/film_grade.slang")
    def shader_source_resource(name: str) -> str:
        from jclarity.ai.toolkit import read_shader

        try:
            return read_shader(name)["source"]
        except ToolkitError as exc:
            raise _ResourceError(str(exc)) from exc

    @server.resource("jclarity://pipelines/{name}", name="pipeline-json", mime_type="application/json",
                     description="A saved pipeline as JSON.")
    def pipeline_resource(name: str) -> str:
        from jclarity.ai.toolkit import load_pipeline

        try:
            return json.dumps(load_pipeline(name)["pipeline"], ensure_ascii=False, indent=2)
        except ToolkitError as exc:
            raise _ResourceError(str(exc)) from exc

    @server.resource("jclarity://outputs", name="outputs", mime_type="application/json",
                     description="Recently exported files.")
    def outputs_resource() -> str:
        return json.dumps(list_outputs(), ensure_ascii=False, indent=2)

    # ---- промпты ------------------------------------------------------------------------------
    @server.prompt(name="create_shader", description="Write a new JClarity shader from a description, verify it with Slang and look at the result.")
    def create_shader(description: str, language: str = "slang") -> str:
        return (
            f"Create a JClarity {language} shader: {description}\n\n"
            "Steps: call get_authoring_guide, write the shader with @param annotations and sensible defaults, "
            "compile_shader until there are no errors, preview_shader (compare=true) and LOOK at the image, "
            "refine if needed, then save_shader with a descriptive file name. Finally summarise the parameters."
        )

    @server.prompt(name="fix_shader", description="Diagnose and fix compilation errors or a bad look of an existing shader.")
    def fix_shader(name: str, problem: str = "it does not compile") -> str:
        return (
            f"Shader '{name}' has a problem: {problem}.\n\n"
            "Use read_shader(include_compile=true) to see the diagnostics, fix the source, verify with compile_shader and "
            "preview_shader, then save_shader (overwrite) and explain what was wrong."
        )

    @server.prompt(name="design_pipeline", description="Design a multi-pass pipeline for a goal and run it on a file.")
    def design_pipeline(goal: str, input_path: str = "") -> str:
        target = f"Input file: {input_path}." if input_path else "No input file given: use the built-in test card (input.kind='procedural')."
        return (
            f"Goal: {goal}\n{target}\n\n"
            "Use list_shaders to see what exists (write new shaders when needed), build a PipelineSpec, "
            "validate_pipeline, render_preview and check the result visually, then run_pipeline with a suitable export "
            "format (see list_export_formats). Report the output path."
        )

    return server


# --------------------------------------------------------------------------- HTTP-приложение --
def create_http_app(server: Any, path: str = "/mcp", host: str = "127.0.0.1"):
    """ASGI-приложение Streamable HTTP для ``server``. Совместимо с SDK 1.x и 2.x."""
    try:
        return server.streamable_http_app(streamable_http_path=path, host=host)
    except TypeError:  # SDK 1.x: путь задаётся в настройках сервера
        try:
            server.settings.streamable_http_path = path
        except Exception:  # pragma: no cover
            pass
        return server.streamable_http_app()
