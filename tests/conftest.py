"""Общие фикстуры. Рабочий корень JClarity для тестов — временная папка (JCLARITY_ROOT), задаётся ДО импорта пакета."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

_ROOT = Path(tempfile.mkdtemp(prefix="jclarity_tests_"))
shutil.copytree(PROJECT / "shaders", _ROOT / "shaders")
(_ROOT / "pipelines").mkdir()
os.environ["JCLARITY_ROOT"] = str(_ROOT)

from jclarity.config import reset_settings_cache  # noqa: E402

reset_settings_cache()

from jclarity.tools_locator import find_ffmpeg, find_ffprobe, find_slangc  # noqa: E402

HAS_SLANG = find_slangc() is not None
HAS_FFMPEG = find_ffmpeg() is not None


def _gpu_ok() -> bool:
    try:
        from jclarity.media.gpu_renderer import create_gl_context

        ctx = create_gl_context()
        ctx.release()
        return True
    except Exception:
        return False


HAS_GPU = _gpu_ok()


def pytest_collection_modifyitems(config, items):
    skips = {
        "slang": (HAS_SLANG, "slangc не найден (запустите install.sh / install_windows.bat)"),
        "ffmpeg": (HAS_FFMPEG, "ffmpeg не найден"),
        "gpu": (HAS_GPU, "нет OpenGL 3.3 контекста для ModernGL"),
    }
    try:
        import playwright.sync_api  # noqa: F401

        browser_ok = True
    except Exception:
        browser_ok = False
    skips["browser"] = (browser_ok, "playwright не установлен (pip install playwright && playwright install chromium)")
    for item in items:
        for marker, (ok, reason) in skips.items():
            if marker in item.keywords and not ok:
                item.add_marker(pytest.mark.skip(reason=reason))


@pytest.fixture(scope="session")
def root() -> Path:
    return _ROOT


@pytest.fixture(scope="session")
def fixtures() -> Path:
    return PROJECT / "tests" / "fixtures"


@pytest.fixture(scope="session")
def shaders_dir() -> Path:
    return _ROOT / "shaders"


@pytest.fixture(scope="session")
def media(tmp_path_factory) -> dict[str, Path]:
    """Небольшие образцы: PNG, JPEG с EXIF-поворотом, видео со звуком, «PNG под видом mp4»."""
    from PIL import Image

    from jclarity.media.testcard import make_testcard

    d = tmp_path_factory.mktemp("media")
    out: dict[str, Path] = {}
    card = make_testcard(320, 180)
    out["png"] = d / "card.png"
    card.save(out["png"])
    out["png_as_mp4"] = d / "image_but_named.mp4"
    card.save(out["png_as_mp4"], format="PNG")
    exif = Image.Exif()
    exif[0x0112] = 6
    out["jpeg_rotated"] = d / "rotated.jpg"
    card.convert("RGB").save(out["jpeg_rotated"], exif=exif)
    out["garbage"] = d / "junk.bin"
    out["garbage"].write_bytes(b"not a media file at all " * 10)
    if HAS_FFMPEG:
        ff = find_ffmpeg()
        out["video"] = d / "clip.mp4"
        subprocess.run(
            [ff, "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24:duration=2", "-f", "lavfi", "-i",
             "sine=frequency=440:duration=2", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(out["video"])],
            check=True,
        )
        out["video_video_named_png"] = d / "clip_named.png"
        shutil.copy(out["video"], out["video_video_named_png"])
    return out


def ffprobe_json(path: Path) -> dict:
    import json

    ffprobe = find_ffprobe(None, find_ffmpeg())
    assert ffprobe, "ffprobe нужен для проверки результатов"
    r = subprocess.run([ffprobe, "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)], capture_output=True, text=True)
    return json.loads(r.stdout)


@pytest.fixture(scope="session")
def live_server(root):
    """Настоящий uvicorn в фоновом потоке (нужен для MCP-over-HTTP и браузерных тестов)."""
    import socket
    import threading
    import time

    import uvicorn

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    from jclarity.web.app import app

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    t0 = time.time()
    while not server.started and time.time() - t0 < 30:
        time.sleep(0.1)
    assert server.started, "uvicorn не запустился"
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(10)
