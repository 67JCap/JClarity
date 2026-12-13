"""Инструменты ИИ (единый реестр) и MCP-сервер: stdio-процесс и Streamable HTTP — настоящими клиентами SDK."""

import asyncio
import base64
import json
import os
import re
import sys
from pathlib import Path

import pytest

from jclarity.ai import toolkit as tk
from jclarity.ai.manifest import get_ai_tools_schema

pytestmark = [pytest.mark.slang, pytest.mark.gpu]

BLUR = (Path(__file__).parent.parent / "shaders" / "blur.slang").read_text(encoding="utf-8")


def g(obj, name):
    """Атрибут клиентских моделей MCP: snake_case (SDK 2.x) или camelCase (SDK 1.x)."""
    if hasattr(obj, name):
        return getattr(obj, name)
    return getattr(obj, re.sub(r"_([a-z])", lambda m: m.group(1).upper(), name))


def payload(result):
    return g(result, "structured_content") or json.loads(result.content[0].text)


def http_client():
    try:
        from mcp.client.streamable_http import streamable_http_client as client       # SDK 2.x
    except ImportError:
        from mcp.client.streamable_http import streamablehttp_client as client        # SDK 1.x
    return client


# ------------------------------------------------------------------------------ реестр / toolkit --
def test_registry_and_schemas():
    expected = {"inspect_capabilities", "get_authoring_guide", "list_shaders", "read_shader", "compile_shader", "save_shader", "delete_shader",
                "list_export_formats", "inspect_media", "validate_pipeline", "render_preview", "preview_shader", "run_pipeline", "get_job",
                "cancel_job", "list_jobs", "list_outputs", "list_pipelines", "load_pipeline", "save_pipeline", "delete_pipeline"}
    assert expected <= set(tk.TOOLS)
    assert all(t.description for t in tk.TOOLS.values())
    assert tk.TOOLS["delete_shader"].destructive and tk.TOOLS["compile_shader"].read_only and tk.TOOLS["render_preview"].returns_image
    schemas = {s["function"]["name"]: s["function"]["parameters"] for s in get_ai_tools_schema()}
    run = schemas["jclarity_run_pipeline"]
    assert "pipeline" in run["required"] and "ExportSpec" in json.dumps(run)               # полная схема PipelineSpec для LLM
    assert schemas["jclarity_compile_shader"]["properties"]["language"]["enum"] == ["slang", "glsl"]


def test_compile_save_preview_run_via_call_tool(root):
    bad = tk.call_tool("compile_shader", {"source": "float4 fragmentMain() : SV_Target { return nope; }"})
    assert bad["success"] is False and bad["diagnostics"][0]["line"] == 1 and "nope" in bad["diagnostics"][0]["full_message"]

    refused = tk.call_tool("save_shader", {"name": "agent_broken", "source": "garbage"})
    assert refused["saved"] is False and not (root / "shaders" / "agent_broken.slang").exists()      # сломанный шейдер не сохраняется

    ok = tk.call_tool("save_shader", {"name": "agent_blur", "source": BLUR})
    assert ok["saved"] and ok["created"] and (root / "shaders" / "agent_blur.slang").read_text(encoding="utf-8") == BLUR
    assert [p["name"] for p in ok["parameters"]] == ["u_radius"]
    with pytest.raises(tk.ToolkitError, match="уже существует"):
        tk.call_tool("save_shader", {"name": "agent_blur", "source": BLUR, "overwrite": False})

    prev = tk.call_tool("preview_shader", {"shader": "agent_blur.slang", "params": {"u_radius": 6}, "max_size": 300})
    png = base64.b64decode(prev["image_png_base64"])
    assert png[:4] == b"\x89PNG" and prev["compare"] is True and prev["width"] == 606

    run = tk.call_tool("run_pipeline", {"pipeline": {"input": {"kind": "procedural", "width": 160, "height": 90}, "passes": [{"id": "a", "shader_name": "agent_blur.slang"}], "export": {"format": "png", "output_name": "agent_out"}}})
    assert run["started"] and run["status"] == "done" and Path(run["result"]["output_path"]).is_file()
    assert any(f["name"].startswith("agent_out") for f in tk.call_tool("list_outputs")["files"])
    assert tk.call_tool("delete_shader", {"name": "agent_blur.slang"})["deleted"]


def test_write_protection_and_input_validation(monkeypatch):
    from jclarity.services import get_services

    monkeypatch.setattr(get_services().settings.mcp, "allow_write", False)
    with pytest.raises(tk.ToolkitError, match="allow_write"):
        tk.call_tool("save_shader", {"name": "x", "source": BLUR})
    with pytest.raises(tk.ToolkitError):
        tk.call_tool("delete_shader", {"name": "film_grade.slang"})
    with pytest.raises(tk.ToolkitError, match="Неверные аргументы"):
        tk.call_tool("preview_shader", {"max_size": 5})                                       # нарушены границы схемы
    with pytest.raises(tk.ToolkitError):
        tk.call_tool("read_shader", {"name": "../../etc/passwd"})


def test_validate_pipeline_reports_without_rendering():
    rep = tk.call_tool("validate_pipeline", {"pipeline": {"passes": [{"id": "a", "shader_name": "nope.slang"}]}})
    assert rep["valid"] is False and "nope.slang" in rep["errors"][0]


# ------------------------------------------------------------------------------ MCP по stdio --
def test_mcp_over_real_stdio_process(root):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def go():
        env = {**os.environ, "JCLARITY_ROOT": str(root), "PYTHONPATH": str(Path(__file__).parent.parent)}
        params = StdioServerParameters(command=sys.executable, args=["-m", "jclarity.mcp_server"], env=env, cwd=str(Path(__file__).parent.parent))
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as s:
                init = await s.initialize()
                assert g(init, "server_info").name == "JClarity" and init.instructions
                tools = {t.name: t for t in (await s.list_tools()).tools}
                assert set(tk.TOOLS) <= set(tools)
                assert g(tools["render_preview"], "input_schema")["required"] == ["pipeline"]

                res = await s.call_tool("compile_shader", {"source": "garbage"})
                assert payload(res)["success"] is False

                res = await s.call_tool("preview_shader", {"shader": "crt_retro.slang", "max_size": 256})
                kinds = [type(c).__name__ for c in res.content]
                assert "ImageContent" in kinds and base64.b64decode(next(c.data for c in res.content if type(c).__name__ == "ImageContent"))[:4] == b"\x89PNG"

                err = await s.call_tool("read_shader", {"name": "does_not_exist.slang"})       # понятная причина, а не «Error executing tool»
                assert g(err, "is_error") and "не найден" in err.content[0].text

                res = await s.call_tool("run_pipeline", {"pipeline": {"input": {"kind": "procedural", "width": 96, "height": 54}, "passes": [], "export": {"format": "jpg", "output_name": "stdio_out"}}})
                assert payload(res)["status"] == "done"

                uris = {str(x.uri) for x in (await s.list_resources()).resources}
                assert {"jclarity://guide/shader-authoring", "jclarity://capabilities", "jclarity://shaders"} <= uris
                guide = await s.read_resource("jclarity://guide/shader-authoring")
                assert "TEXCOORD0" in guide.contents[0].text and "@param" in guide.contents[0].text
                shader = await s.read_resource("jclarity://shaders/film_grade.slang")
                assert "u_contrast" in shader.contents[0].text
                assert {p.name for p in (await s.list_prompts()).prompts} == {"create_shader", "fix_shader", "design_pipeline"}

    asyncio.run(go())


def test_mcp_over_streamable_http_inside_the_web_app(live_server):
    from mcp import ClientSession

    async def go():
        async with http_client()(f"{live_server}/mcp") as streams:
            async with ClientSession(streams[0], streams[1]) as s:
                await s.initialize()
                assert len((await s.list_tools()).tools) >= 20
                caps = payload(await s.call_tool("inspect_capabilities", {}))
                assert caps["slang"]["available"] and caps["gpu"]["available"]
                saved = payload(await s.call_tool("save_shader", {"name": "http_agent", "source": BLUR}))
                assert saved["saved"]

    asyncio.run(go())
    import urllib.request

    names = [s["name"] for s in json.load(urllib.request.urlopen(f"{live_server}/api/shaders"))["shaders"]]
    assert "http_agent.slang" in names                              # то, что сделал агент, сразу видно веб-приложению
    assert urllib.request.urlopen(f"{live_server}/").status == 200   # MCP, смонтированный в корень, не затеняет страницы


def test_print_config_cli(root):
    import subprocess

    out = subprocess.run([sys.executable, "-m", "jclarity.mcp_server", "--print-config"], capture_output=True, text=True, env={**os.environ, "JCLARITY_ROOT": str(root)}, cwd=str(Path(__file__).parent.parent))
    cfg = json.loads(out.stdout)["mcpServers"]["jclarity"]
    assert cfg["args"] == ["-m", "jclarity.mcp_server"] and cfg["env"]["JCLARITY_ROOT"] == str(root)
