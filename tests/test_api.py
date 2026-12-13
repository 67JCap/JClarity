"""REST + WebSocket: загрузка с автоопределением типа, задания, результаты, шейдеры, пайплайны, инструменты ИИ."""

import io
import time

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from tests.conftest import HAS_FFMPEG

pytestmark = [pytest.mark.slang, pytest.mark.gpu]


@pytest.fixture(scope="module")
def client():
    from jclarity.web.app import app

    with TestClient(app) as c:
        yield c


def wait_job(client, jid, timeout=90):
    t = time.time()
    while time.time() - t < timeout:
        j = client.get(f"/api/jobs/{jid}").json()
        if j["status"] in ("done", "error", "cancelled"):
            return j
        time.sleep(0.2)
    raise AssertionError("job timeout")


def test_pages_and_static_are_served(client):
    for url in ("/", "/sandbox", "/static/js/studio.js", "/static/js/lib/gl.js", "/static/css/app.css", "/api/health"):
        assert client.get(url).status_code == 200, url
    assert "Cache-Control" in client.get("/static/js/studio.js").headers and client.get("/static/js/studio.js").headers["Cache-Control"] == "no-store"


def test_capabilities_and_formats(client):
    caps = client.get("/api/capabilities").json()
    assert caps["slang"]["available"] and len(caps["formats"]) >= 16 and caps["mcp"]["enabled"]
    assert {f["id"] for f in client.get("/api/formats").json()["formats"]} >= {"png", "mp4", "mov", "gif", "webm", "png_seq"}


def test_upload_detects_kind_by_content(client, media):
    r = client.post("/api/media/upload", files={"file": ("pretend_video.mp4", media["png_as_mp4"].read_bytes(), "video/mp4")})
    assert r.status_code == 200 and r.json()["kind"] == "image" and r.json()["info"]["width"] == 320
    if HAS_FFMPEG:
        r = client.post("/api/media/upload", files={"file": ("pretend_image.png", media["video"].read_bytes(), "image/png")})
        j = r.json()
        assert r.status_code == 200 and j["kind"] == "video" and j["info"]["has_audio"] and j["needs_proxy"] is False
        assert client.get(j["url"], headers={"Range": "bytes=0-99"}).status_code == 206          # перемотка видео в браузере


def test_upload_rejects_garbage_without_leaving_files(client, media, root):
    before = len(list((root / "workspace" / "uploads").iterdir()))
    r = client.post("/api/media/upload", files={"file": ("x.bin", media["garbage"].read_bytes(), "application/octet-stream")})
    assert r.status_code == 415 and "формат" in r.json()["detail"].lower()
    assert len(list((root / "workspace" / "uploads").iterdir())) == before


def test_job_lifecycle_and_download(client):
    spec = {"input": {"kind": "procedural", "width": 256, "height": 144, "duration_sec": 0.4, "fps": 10}, "passes": [{"id": "a", "shader_name": "film_grade.slang"}], "export": {"format": "gif", "output_name": "api_job"}}
    job = client.post("/api/jobs", json=spec).json()
    done = wait_job(client, job["id"])
    assert done["status"] == "done" and done["progress"] == 1.0 and done["result"]["frames_processed"] == 4
    name = done["result"]["output_path"].replace("\\", "/").split("/")[-1]
    dl = client.get(f"/api/outputs/{name}/download")
    assert dl.status_code == 200 and dl.headers["content-type"] == "image/gif" and dl.content[:3] == b"GIF"
    assert any(f["name"] == name for f in client.get("/api/outputs").json()["files"])
    assert client.delete(f"/api/outputs/{name}").json()["deleted"]


def test_invalid_job_is_rejected_with_reasons(client):
    r = client.post("/api/jobs", json={"input": {"kind": "image", "path": "/no/file.png"}, "passes": [{"id": "a", "shader_name": "film_grade.slang"}]})
    assert r.status_code == 422 and r.json()["detail"]["errors"]


def test_shader_crud_and_compile(client):
    src = open(__import__("pathlib").Path(__file__).parent.parent / "shaders" / "blur.slang", encoding="utf-8").read()
    r = client.post("/api/shaders/save", json={"name": "api_made", "source": src}).json()
    assert r["saved"] and r["created"] and r["name"] == "api_made.slang" and r["compile_result"]["success"]
    assert "api_made.slang" in [s["name"] for s in client.get("/api/shaders").json()["shaders"]]
    got = client.get("/api/shaders/api_made.slang").json()
    assert got["source"] == src and got["compile_result"]["webgl2_source"].startswith("#version 300 es")
    broken = client.post("/api/shaders/save", json={"name": "api_made", "source": "garbage"}).json()           # редактор сохраняет всегда
    assert broken["saved"] and not broken["compile_result"]["success"]
    assert client.delete("/api/shaders/api_made.slang").json()["deleted"] and client.get("/api/shaders/api_made.slang").status_code == 404
    assert client.get("/api/shaders/..%2F..%2Fetc%2Fpasswd").status_code in (400, 404)


def test_shader_upload_never_overwrites(client):
    glsl = b"uniform sampler2D u_input_tex; in vec2 v_uv; out vec4 c; void main(){ c = texture(u_input_tex, v_uv); }\n"
    a = client.post("/api/shaders/upload", files=[("files", ("dropped.glsl", glsl, "text/plain"))]).json()
    b = client.post("/api/shaders/upload", files=[("files", ("dropped.glsl", glsl, "text/plain"))]).json()
    assert a["saved"][0]["name"] == "dropped.glsl" and b["saved"][0]["name"] == "dropped_1.glsl"
    bad = client.post("/api/shaders/upload", files=[("files", ("evil.exe", b"MZ", "application/octet-stream"))]).json()
    assert bad["errors"] and not bad["saved"]


def test_pipeline_presets_roundtrip(client):
    spec = {"name": "preset_t", "passes": [{"id": "a", "shader_name": "crt_retro.slang", "params": {"u_scanlines": 0.4}}], "export": {"format": "webp", "output_name": "x"}}
    assert client.put("/api/pipelines/preset_t", json=spec).json()["saved"]
    lst = client.get("/api/pipelines").json()["pipelines"]
    assert any(p["name"] == "preset_t" and p["passes"] == 1 and p["format"] == "webp" for p in lst)
    assert client.get("/api/pipelines/preset_t").json()["passes"][0]["params"]["u_scanlines"] == 0.4
    assert client.delete("/api/pipelines/preset_t").json()["deleted"] and client.get("/api/pipelines/preset_t").status_code == 404


def test_server_preview_png(client):
    spec = {"input": {"kind": "procedural", "width": 320, "height": 180}, "passes": [{"id": "a", "shader_name": "edge_neon.slang"}]}
    r = client.post("/api/pipeline/preview?max_dim=200&compare=true", json=spec)
    assert r.status_code == 200 and Image.open(io.BytesIO(r.content)).size == (406, 112)


def test_ai_tool_endpoints(client):
    tools = client.get("/api/ai/tools").json()["tools"]
    assert len(tools) >= 20 and {"jclarity_compile_shader", "jclarity_preview_shader", "jclarity_run_pipeline"} <= {t["function"]["name"] for t in tools}
    r = client.post("/api/ai/tools/jclarity_compile_shader", json={"source": "garbage"}).json()
    assert r["success"] is False and r["diagnostics"]
    assert client.post("/api/ai/tools/nope", json={}).status_code == 400
    info = client.get("/api/mcp/info").json()
    assert info["enabled"] and info["http_url"].endswith("/mcp") and "mcpServers" in info["stdio_config"]


def test_websocket_hello_and_shader_push(client):
    src = open(__import__("pathlib").Path(__file__).parent.parent / "shaders" / "passthrough.slang", encoding="utf-8").read()
    with client.websocket_connect("/ws/events") as ws:
        hello = ws.receive_json()
        assert hello["event"] == "connected" and hello["boot_id"] and "hot_reload" in hello
        client.post("/api/shaders/save", json={"name": "ws_probe", "source": src})
        msg = ws.receive_json()
        assert msg["event"] == "shader_updated" and msg["shader_name"] == "ws_probe.slang" and msg["compile_result"]["success"]
    client.delete("/api/shaders/ws_probe.slang")


@pytest.mark.ffmpeg
def test_proxy_for_non_browser_formats(client, media, root):
    import subprocess

    from jclarity.tools_locator import find_ffmpeg

    mov = root / "workspace" / "uploads" / "prores_t.mov"
    subprocess.run([find_ffmpeg(), "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=12:duration=1", "-c:v", "prores_ks", str(mov)], check=True)
    up = client.post("/api/media/upload", files={"file": ("prores_t.mov", mov.read_bytes(), "video/quicktime")}).json()
    assert up["kind"] == "video" and up["needs_proxy"] is True
    px = client.post("/api/media/proxy", json={"path": up["path"]}).json()
    assert px["url"].startswith("/proxy/") and client.get(px["url"]).status_code == 200
