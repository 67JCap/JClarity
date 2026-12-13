"""Движок конвейера: сквозные сценарии экспорта на реальных Slang + GPU (+ ffmpeg)."""

import threading
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from jclarity.media.formats import list_formats
from jclarity.pipeline.engine import PipelineEngine
from jclarity.pipeline.models import ExportSpec, InputKind, MediaInput, PipelineSpec, ShaderPassSpec
from tests.conftest import HAS_FFMPEG, ffprobe_json

pytestmark = [pytest.mark.slang, pytest.mark.gpu]


@pytest.fixture(scope="module")
def eng():
    return PipelineEngine()


def spec(passes=None, export=None, inp=None):
    return PipelineSpec(
        input=inp or MediaInput(width=320, height=180, duration_sec=0.5, fps=10),
        passes=passes if passes is not None else [ShaderPassSpec(id="p", shader_name="film_grade.slang")],
        export=export or ExportSpec(format="png", output_name="t"),
    )


def stream(path, kind="video"):
    d = ffprobe_json(path)
    return next((s for s in d["streams"] if s["codec_type"] == kind), None), d["format"]


def test_png_with_omitted_params_is_not_black(eng):
    r = eng.execute(spec([ShaderPassSpec(id="a", shader_name="passthrough.slang")], ExportSpec(format="png", output_name="nonblack")))
    assert r.success, r.errors
    im = Image.open(r.output_path).convert("RGB")
    assert (im.size, r.format, r.frames_processed) == ((320, 180), "png", 1)
    assert sum(im.resize((1, 1)).getpixel((0, 0))) / 3 > 50


def test_image_input_to_jpeg_scaled(eng, media):
    r = eng.execute(spec(inp=MediaInput(kind=InputKind.IMAGE, path=str(media["png"])), export=ExportSpec(format="jpg", output_name="scaled", scale=0.5, quality=70)))
    assert r.success, r.errors
    assert Image.open(r.output_path).size == (160, 90) and r.output_path.endswith(".jpg")


def test_wrong_kind_is_corrected_by_content(eng, media):
    r = eng.execute(spec(inp=MediaInput(kind=InputKind.VIDEO, path=str(media["png_as_mp4"])), export=ExportSpec(format="png", output_name="mismatch")))
    assert r.success and any("автоматически" in w for w in r.warnings)


def test_exif_rotated_photo_comes_out_upright(eng, media):
    r = eng.execute(spec(inp=MediaInput(kind=InputKind.AUTO, path=str(media["jpeg_rotated"])), passes=[], export=ExportSpec(format="png", output_name="upright")))
    assert r.success and (r.width, r.height) == (180, 320)


def test_output_names_never_overwrite_silently(eng):
    a = eng.execute(spec([], ExportSpec(format="png", output_name="same_name")))
    b = eng.execute(spec([], ExportSpec(format="png", output_name="same_name")))
    c = eng.execute(spec([], ExportSpec(format="png", output_name="same_name", overwrite=True)))
    assert Path(a.output_path).name == "same_name.png" and Path(b.output_path).name == "same_name_001.png" and Path(c.output_path).name == "same_name.png"


@pytest.mark.ffmpeg
def test_video_keeps_audio_and_geometry(eng, media):
    r = eng.execute(spec(inp=MediaInput(kind=InputKind.AUTO, path=str(media["video"])), export=ExportSpec(format="mp4", output_name="av", preset="ultrafast")))
    assert r.success, r.errors
    v, fmt = stream(r.output_path)
    a, _ = stream(r.output_path, "audio")
    assert (v["codec_name"], v["width"], v["height"], v["pix_fmt"]) == ("h264", 320, 180, "yuv420p") and v.get("color_space") == "bt709"
    assert a["codec_name"] == "aac" and abs(float(fmt["duration"]) - 2.0) < 0.15 and r.frames_processed == 48


@pytest.mark.ffmpeg
def test_trim_range_and_prores(eng, media):
    inp = MediaInput(kind=InputKind.AUTO, path=str(media["video"]), start_sec=0.5, end_sec=1.5)
    r = eng.execute(spec(inp=inp, export=ExportSpec(format="mov", output_name="trim")))
    assert r.success, r.errors
    v, fmt = stream(r.output_path)
    assert v["codec_name"] == "prores" and abs(float(fmt["duration"]) - 1.0) < 0.1 and r.frames_processed == 24


@pytest.mark.ffmpeg
def test_odd_size_is_adjusted_for_yuv420(eng):
    r = eng.execute(spec(export=ExportSpec(format="mp4", output_name="odd", width=321, height=181, preset="ultrafast")))
    assert r.success and (r.width, r.height) == (322, 182) and any("чётного" in w for w in r.warnings)


@pytest.mark.ffmpeg
def test_start_frame_export_from_video(eng, media):
    r = eng.execute(spec(inp=MediaInput(kind=InputKind.AUTO, path=str(media["video"]), start_sec=1.0), export=ExportSpec(format="png", output_name="vframe")))
    assert r.success and r.frames_processed == 1 and Image.open(r.output_path).size == (320, 180)


def test_every_available_format_produces_a_valid_file(eng):
    for f in (x for x in list_formats() if x.available):
        r = eng.execute(spec(export=ExportSpec(format=f.id, output_name=f"fmt_{f.id}", preset="ultrafast", quality_crf=30)))
        assert r.success, f"{f.id}: {r.errors}"
        p = Path(r.output_path)
        assert p.suffix == f.extension and p.stat().st_size > 0, f.id
        if f.backend == "ffmpeg" and f.id not in ("webp_anim",):
            v, _ = stream(p)
            assert v and v["width"] == 320, f.id
        if f.id == "png_seq":
            assert len(zipfile.ZipFile(p).namelist()) == r.frames_processed == 5
        if f.id == "webp_anim":
            assert getattr(Image.open(p), "n_frames", 1) == 5


@pytest.mark.ffmpeg
def test_alpha_survives_in_alpha_capable_formats(eng):
    s = spec([ShaderPassSpec(id="a", shader_name="passthrough.slang")], ExportSpec(format="mov_prores4444", output_name="alpha"), MediaInput(width=320, height=180, duration_sec=0.3, fps=10, test_pattern="alpha"))
    r = eng.execute(s)
    assert r.success, r.errors
    import subprocess

    from jclarity.tools_locator import find_ffmpeg

    raw = subprocess.run([find_ffmpeg(), "-v", "error", "-i", r.output_path, "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgba", "-"], capture_output=True).stdout
    import numpy as np

    a = np.frombuffer(raw, dtype=np.uint8).reshape(180, 320, 4)[..., 3]
    assert a.min() == 0 and a.max() == 255


def test_progress_and_cancel_cleanup(eng, root):
    seen: list[tuple[int, int]] = []
    ev = threading.Event()

    def progress(done, total, _msg):
        seen.append((done, total))
        if done >= 6:
            ev.set()

    s = spec(export=ExportSpec(format="mp4" if HAS_FFMPEG else "png_seq", output_name="cancelme", preset="ultrafast"), inp=MediaInput(width=320, height=180, duration_sec=20, fps=30))
    r = eng.execute(s, progress=progress, cancel=ev)
    assert r.cancelled and not r.success
    assert seen and seen[-1][1] == 600
    assert not list((root / "workspace" / "outputs").glob("cancelme*"))         # недописанный файл удалён


def test_errors_are_actionable(eng):
    assert "не найден" in eng.execute(spec([ShaderPassSpec(id="a", shader_name="nope.slang")])).errors[0]
    bad = ShaderPassSpec(id="b", source="float4 fragmentMain(float2 uv : TEXCOORD0) : SV_Target { return foo; }", language="slang")
    err = eng.execute(spec([bad])).errors[0]
    assert "L1:" in err and "foo" in err
    assert "не найден" in eng.execute(spec(inp=MediaInput(kind=InputKind.IMAGE, path="/no/such/file.png"))).errors[0]


def test_inline_source_pass_and_validate(eng):
    inline = ShaderPassSpec(id="i", source='uniform float u_k;\n// @param u_k float default=0.5\nstruct I { float2 v : TEXCOORD0; };\n[shader("fragment")]\nfloat4 fragmentMain(I i) : SV_Target { return float4(u_k, u_k, u_k, 1); }', language="slang")
    r = eng.execute(spec([inline], ExportSpec(format="png", output_name="inline")))
    assert r.success and abs(Image.open(r.output_path).convert("L").getpixel((5, 5)) - 128) <= 2        # default 0.5 применён
    report = eng.validate(spec([ShaderPassSpec(id="x", shader_name="nope.slang")]))
    assert not report["valid"] and report["errors"]
    assert eng.validate(spec())["valid"]


def test_server_preview_compare_panel_sizes(eng):
    from jclarity.pipeline.models import PipelineSpec

    png, meta = eng.render_preview(spec(), max_dim=200, compare=True)
    im = Image.open(__import__("io").BytesIO(png))
    assert im.size == (200 * 2 + 6, 112) and meta["compare"] is True
    png2, _ = eng.render_preview(spec(), max_dim=200, compare=False)
    assert Image.open(__import__("io").BytesIO(png2)).size == (200, 112)
