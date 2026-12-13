"""Таймлайн со слоями на реальных Slang + GPU (+ ffmpeg): наложение, общие проходы, раздельный экспорт, звук, нарезка."""

from __future__ import annotations

import io
import threading
import zipfile
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from jclarity.media.compositor import composite
from jclarity.media.gpu_renderer import OffscreenRenderer
from jclarity.media.testcard import testcard_rgba as card
from jclarity.pipeline.engine import PipelineEngine
from jclarity.pipeline.models import (
    ClipSpec,
    ExportSpec,
    InputKind,
    LayerSpec,
    MediaInput,
    PipelineSpec,
    ShaderPassSpec,
)
from tests.conftest import HAS_FFMPEG, ffprobe_json

pytestmark = [pytest.mark.slang, pytest.mark.gpu]

W, H, FPS = 160, 90, 10


@pytest.fixture(scope="module")
def eng():
    return PipelineEngine()


def proc(duration: float, pattern: str = "colorbars", w: int = W, h: int = H) -> MediaInput:
    return MediaInput(kind=InputKind.PROCEDURAL, width=w, height=h, duration_sec=duration, fps=FPS, test_pattern=pattern)


def bw() -> ShaderPassSpec:
    return ShaderPassSpec(id="bw", shader_name="black_and_white.slang")


def timeline(clips, layers=None, passes=None, **export) -> PipelineSpec:
    export.setdefault("format", "png_seq")
    export.setdefault("output_name", "tl")
    export.setdefault("overwrite", True)
    export.setdefault("fps", FPS)  # видео-тесты передают fps=None — тогда берётся частота источника
    return PipelineSpec(name="tl", layers=layers or [], clips=clips, passes=passes or [], export=ExportSpec(**export))


def seq_frames(path: str) -> list[np.ndarray]:
    with zipfile.ZipFile(path) as z:
        names = sorted(n for n in z.namelist() if n.lower().endswith(".png"))
        return [np.asarray(Image.open(io.BytesIO(z.read(n))).convert("RGBA")) for n in names]


def chain_render(eng: PipelineEngine, shader: str, frame: np.ndarray, t: float = 0.0, idx: int = 0) -> np.ndarray:
    passes, _res, errors = eng.build_render_passes(PipelineSpec(passes=[ShaderPassSpec(id="x", shader_name=shader)]))
    assert not errors, errors
    with OffscreenRenderer(frame.shape[1], frame.shape[0], passes) as r:
        return r.render(frame, t, idx)


def stream(path, kind="video"):
    d = ffprobe_json(path)
    return next((s for s in d["streams"] if s["codec_type"] == kind), None), d["format"]


# ---------------------------------------------------------------------------------- классика --
def test_classic_pipeline_reports_one_clip_result(eng):
    spec = PipelineSpec(
        input=proc(0.5), passes=[ShaderPassSpec(id="p", shader_name="passthrough.slang")],
        export=ExportSpec(format="png_seq", output_name="classic_clips", fps=FPS, overwrite=True),
    )
    r = eng.execute(spec)
    assert r.success, r.errors
    assert [(c.index, c.frames_processed, c.start_sec) for c in r.clips] == [(0, 5, 0.0)]


# ------------------------------------------------------------------------------------- слои --
def test_upper_layer_is_composited_over_the_lower_one_with_exact_pixels(eng):
    spec = timeline(
        layers=[LayerSpec(id="base", name="V1"), LayerSpec(id="over", name="V2", opacity=0.5)],
        clips=[
            ClipSpec(id="bg", layer="base", offset_sec=0, input=proc(1.0, "colorbars")),
            ClipSpec(id="fx", layer="over", offset_sec=0.5, input=proc(0.5, "gradient"), passes=[bw()]),
        ],
    )
    r = eng.execute(spec)
    assert r.success, r.errors
    frames = seq_frames(r.output_path)
    assert len(frames) == r.frames_processed == 10

    base = card(W, H, "colorbars")
    over = chain_render(eng, "black_and_white.slang", card(W, H, "gradient"))
    assert all(np.array_equal(f, base) for f in frames[:5]), "до начала верхнего клипа виден только нижний слой"
    for f in frames[5:]:
        assert np.array_equal(f, composite(base, over, 0.5)), "под клипом слоя V2 — смесь 50 %"
    assert [(c.clip_id, c.frames_processed, c.start_sec) for c in r.clips] == [("bg", 10, 0.0), ("fx", 5, 0.5)]


def test_layer_order_decides_what_is_on_top(eng):
    # gradient и checker полностью непрозрачны (у colorbars есть полупрозрачные участки), поэтому верхний слой закрывает нижний целиком
    clips = [
        ClipSpec(id="a", layer="L1", offset_sec=0, input=proc(0.3, "gradient")),
        ClipSpec(id="b", layer="L2", offset_sec=0, input=proc(0.3, "checker")),
    ]
    up = eng.execute(timeline(layers=[LayerSpec(id="L1"), LayerSpec(id="L2")], clips=clips, output_name="order_up"))
    down = eng.execute(timeline(layers=[LayerSpec(id="L2"), LayerSpec(id="L1")], clips=clips, output_name="order_down"))
    assert np.array_equal(seq_frames(up.output_path)[0], card(W, H, "checker"))    # L2 сверху
    assert np.array_equal(seq_frames(down.output_path)[0], card(W, H, "gradient"))  # L1 сверху


def test_hidden_layers_and_disabled_clips_are_not_rendered(eng):
    spec = timeline(
        layers=[LayerSpec(id="a"), LayerSpec(id="hidden", visible=False)],
        clips=[
            ClipSpec(id="shown", layer="a", offset_sec=0, input=proc(0.5, "colorbars")),
            ClipSpec(id="off", layer="a", offset_sec=0.5, enabled=False, input=proc(5.0)),
            ClipSpec(id="ghost", layer="hidden", offset_sec=0, input=proc(9.0, "checker")),
        ],
    )
    r = eng.execute(spec)
    assert r.success, r.errors
    assert r.frames_processed == 5 and [c.clip_id for c in r.clips] == ["shown"]
    assert all(np.array_equal(f, card(W, H, "colorbars")) for f in seq_frames(r.output_path))


def test_each_clip_keeps_its_own_chain(eng):
    spec = timeline(
        clips=[
            ClipSpec(id="gray", input=proc(0.3), passes=[bw()]),
            ClipSpec(id="color", input=proc(0.3)),
        ],
    )
    r = eng.execute(spec)
    assert r.success, r.errors
    frames = seq_frames(r.output_path)
    gray, color = frames[0].astype(int), frames[-1].astype(int)
    assert np.abs(gray[..., 0] - gray[..., 1]).max() <= 1 and np.abs(gray[..., 1] - gray[..., 2]).max() <= 1
    assert np.abs(color[..., 0] - color[..., 2]).max() > 50
    assert [c.frames_processed for c in r.clips] == [3, 3]  # клипы без offset_sec идут подряд на слое


def test_master_passes_apply_once_to_the_composite_of_all_layers(eng):
    spec = timeline(
        layers=[LayerSpec(id="a"), LayerSpec(id="b", opacity=0.5)],
        clips=[
            ClipSpec(id="x", layer="a", offset_sec=0, input=proc(0.3, "colorbars")),
            ClipSpec(id="y", layer="b", offset_sec=0, input=proc(0.3, "checker")),
        ],
        passes=[bw()],
    )
    r = eng.execute(spec)
    assert r.success, r.errors
    expected = chain_render(
        eng, "black_and_white.slang",
        composite(card(W, H, "colorbars"), card(W, H, "checker"), 0.5),
    )
    assert np.array_equal(seq_frames(r.output_path)[1], expected)
    assert r.passes_executed == 1


def test_gap_between_clips_is_transparent_and_flattened_onto_the_background(eng):
    spec = timeline(clips=[
        ClipSpec(id="a", offset_sec=0, input=proc(0.5)),
        ClipSpec(id="b", offset_sec=1.0, input=proc(0.5)),
    ])
    r = eng.execute(spec)
    assert r.success, r.errors
    frames = seq_frames(r.output_path)
    assert len(frames) == 15
    assert all(int(f[..., 3].max()) == 0 for f in frames[5:10]), "пропуск в PNG-последовательности — прозрачный"

    flat = eng.execute(timeline(
        clips=[ClipSpec(id="a", offset_sec=0, input=proc(0.5)), ClipSpec(id="b", offset_sec=1.0, input=proc(0.5))],
        format="bmp", output_name="gap_flat", background="#102030", frame_at_sec=0.7,
    ))
    assert flat.success, flat.errors
    px = Image.open(flat.output_path).convert("RGB").getpixel((10, 10))
    assert all(abs(a - b) <= 1 for a, b in zip(px, (16, 32, 48))), px


def test_clips_of_other_sizes_are_letterboxed_into_the_first_clip_size(eng, tmp_path):
    square = tmp_path / "square.png"
    Image.new("RGB", (100, 100), (200, 30, 30)).save(square)
    spec = timeline(clips=[
        ClipSpec(id="wide", input=proc(0.3)),
        ClipSpec(id="sq", input=MediaInput(kind=InputKind.IMAGE, path=str(square), duration_sec=0.3, fps=FPS)),
    ])
    r = eng.execute(spec)
    assert r.success, r.errors
    assert (r.width, r.height) == (W, H)
    last = seq_frames(r.output_path)[-1]
    assert last.shape == (H, W, 4)
    assert tuple(last[45, 5]) == (0, 0, 0, 255), "поле слева — непрозрачный чёрный"
    assert tuple(last[45, W - 6]) == (0, 0, 0, 255)
    assert abs(int(last[45, W // 2, 0]) - 200) <= 2, "в центре — само изображение"


def test_procedural_clip_of_another_shape_is_letterboxed_like_any_other_clip(eng):
    """Тест-карта тоже клип со своим размером: квадрат 90×90 в кадре 160×90 — по центру, с чёрными полями, а не растянут."""
    spec = timeline(clips=[ClipSpec(id="wide", input=proc(0.2)), ClipSpec(id="sq", input=proc(0.2, "checker", 90, 90))])
    r = eng.execute(spec)
    assert r.success, r.errors
    assert (r.width, r.height) == (W, H)
    last = seq_frames(r.output_path)[-1].astype(int)
    assert tuple(last[45, 5]) == (0, 0, 0, 255), "поле слева — непрозрачный чёрный"
    assert tuple(last[45, W - 6]) == (0, 0, 0, 255)
    x0 = (W - 90) // 2
    assert np.abs(last[:, x0 : x0 + 90] - card(90, 90, "checker").astype(int)).max() <= 1, "в центре — шахматка, нарисованная в 90×90"


def test_procedural_clip_of_the_same_shape_fills_the_frame_at_native_resolution(eng):
    """Одинаковые пропорции — никаких полей, и узор рисуется сразу в разрешении кадра (а не растягивается)."""
    spec = timeline(clips=[ClipSpec(id="a", input=proc(0.2, "colorbars")), ClipSpec(id="b", input=proc(0.2, "checker", 320, 180))])
    r = eng.execute(spec)
    assert r.success, r.errors
    last = seq_frames(r.output_path)[-1].astype(int)
    assert np.abs(last - card(W, H, "checker").astype(int)).max() <= 1


def test_overlapping_clips_on_one_layer_are_rejected(eng):
    spec = timeline(clips=[
        ClipSpec(id="a", offset_sec=0, input=proc(1.0)),
        ClipSpec(id="b", offset_sec=0.5, input=proc(1.0)),
    ])
    v = eng.validate(spec)
    assert not v["valid"] and any("пересекаются" in e for e in v["errors"])
    r = eng.execute(spec)
    assert not r.success and "пересекаются" in r.errors[0]


def test_missing_source_names_the_clip(eng):
    spec = timeline(clips=[
        ClipSpec(id="ok", input=proc(0.3)),
        ClipSpec(id="broken", name="Потерянный", input=MediaInput(kind=InputKind.IMAGE, path="nope/missing.png")),
    ])
    v = eng.validate(spec)
    assert not v["valid"] and any(e.startswith("Клип «Потерянный»:") and "не найден" in e for e in v["errors"])


def test_shader_errors_are_prefixed_with_the_clip(eng):
    spec = timeline(clips=[ClipSpec(id="c", name="Титры", input=proc(0.3), passes=[ShaderPassSpec(id="n", shader_name="no_such.slang")])])
    assert any(e.startswith("Клип «Титры»:") for e in eng.validate(spec)["errors"])


def test_timeline_without_visible_clips_is_an_error(eng):
    spec = timeline(layers=[LayerSpec(id="a", visible=False)], clips=[ClipSpec(id="c", layer="a", input=proc(0.3))])
    assert any("нет ни одного включённого клипа" in e for e in eng.validate(spec)["errors"])


# ----------------------------------------------------------------------------- раздельный экспорт --
def test_separate_export_writes_one_file_per_clip(eng):
    spec = timeline(
        clips=[
            ClipSpec(id="one", name="Intro", input=proc(0.3), passes=[bw()]),
            ClipSpec(id="two", name="Wide shot", input=proc(0.4, "gradient", 200, 100)),
            ClipSpec(id="three", name="Outro", input=proc(0.2, "checker")),
        ],
        format="png_seq", output_name="sep", timeline_mode="separate",
    )
    seen, progress = [], []
    r = eng.execute(spec, progress=lambda d, t, m: progress.append((d, t)), on_clip=lambda i, n, name: seen.append((i, n, name)))
    assert r.success, r.errors
    names = [Path(f).name for f in r.files]
    assert names == ["sep_01_Intro.zip", "sep_02_Wide_shot.zip", "sep_03_Outro.zip"]
    assert [(c.width, c.height, c.frames_processed) for c in r.clips] == [(W, H, 3), (200, 100, 4), (W, H, 2)]
    assert [len(seq_frames(f)) for f in r.files] == [3, 4, 2]
    assert [Path(c.output_path).name for c in r.clips] == names
    assert seen == [(0, 3, "Intro"), (1, 3, "Wide shot"), (2, 3, "Outro")]
    assert progress[-1][0] == progress[-1][1] == 9, "прогресс считается по сумме кадров всех клипов"
    first = seq_frames(r.files[0])[0].astype(int)
    assert np.abs(first[..., 0] - first[..., 1]).max() <= 1, "собственная цепочка клипа применена"


def test_separate_export_applies_master_passes_to_every_clip(eng):
    spec = timeline(
        clips=[ClipSpec(id="a", input=proc(0.2)), ClipSpec(id="b", input=proc(0.2, "gradient"))],
        passes=[bw()], format="png_seq", output_name="sep_master", timeline_mode="separate",
    )
    r = eng.execute(spec)
    assert r.success, r.errors
    for f in r.files:
        px = seq_frames(f)[0].astype(int)
        assert np.abs(px[..., 0] - px[..., 2]).max() <= 1


def test_separate_export_of_images_takes_the_first_frame_of_each_clip(eng):
    spec = timeline(
        clips=[ClipSpec(id="a", name="A", input=proc(1.0, "colorbars")), ClipSpec(id="b", name="B", input=proc(1.0, "checker"))],
        format="png", output_name="stills", timeline_mode="separate",
    )
    r = eng.execute(spec)
    assert r.success, r.errors
    assert [Path(f).name for f in r.files] == ["stills_01_A.png", "stills_02_B.png"]
    assert np.array_equal(np.asarray(Image.open(r.files[1]).convert("RGBA")), card(W, H, "checker"))


def test_single_clip_in_separate_mode_keeps_the_plain_name(eng):
    spec = timeline(clips=[ClipSpec(id="solo", input=proc(0.2))], format="png_seq", output_name="solo_plain", timeline_mode="separate")
    r = eng.execute(spec)
    assert r.success and Path(r.output_path).name == "solo_plain.zip"


def test_cancelling_a_batch_keeps_the_files_already_written(eng):
    cancel = threading.Event()
    spec = timeline(
        clips=[ClipSpec(id="a", input=proc(0.2)), ClipSpec(id="b", input=proc(0.2)), ClipSpec(id="c", input=proc(0.2))],
        format="png_seq", output_name="cancelled_batch", timeline_mode="separate",
    )

    def on_clip(i, n, name):
        if i == 1:
            cancel.set()

    r = eng.execute(spec, cancel=cancel, on_clip=on_clip)
    assert r.cancelled and not r.success
    assert [Path(f).name for f in r.files] == ["cancelled_batch_01_a.zip"]
    assert Path(r.files[0]).exists()


# --------------------------------------------------------------------------------- изображения --
def test_image_export_takes_the_frame_at_the_requested_timeline_time(eng):
    spec = timeline(
        clips=[ClipSpec(id="a", input=proc(0.5, "colorbars")), ClipSpec(id="b", input=proc(0.5, "gradient"))],
        format="png", output_name="at_time", frame_at_sec=0.7,
    )
    r = eng.execute(spec)
    assert r.success, r.errors
    assert np.array_equal(np.asarray(Image.open(r.output_path).convert("RGBA")), card(W, H, "gradient"))


# ----------------------------------------------------------------------------- сводка и превью --
def test_describe_timeline_lists_layers_clips_and_totals(eng):
    spec = timeline(
        layers=[LayerSpec(id="a", name="Основа"), LayerSpec(id="b", name="Титры", opacity=0.8, blend="screen", muted=True)],
        clips=[
            ClipSpec(id="x", layer="a", input=proc(2.0)),
            ClipSpec(id="y", layer="b", offset_sec=1.5, input=proc(1.0), passes=[bw()]),
        ],
        passes=[ShaderPassSpec(id="m", shader_name="passthrough.slang")],
    )
    d = eng.describe_timeline(spec)
    assert d["duration_sec"] == 2.5 and d["total_frames"] == 25
    assert d["output"] == {"fps": FPS, "width": W, "height": H}
    assert [(ly["id"], ly["blend"], ly["muted"], ly["clips"]) for ly in d["layers"]] == [("a", "normal", False, ["x"]), ("b", "screen", True, ["y"])]
    y = next(c for c in d["clips"] if c["id"] == "y")
    assert (y["layer"], y["offset_sec"], y["end_sec"], y["passes"]) == ("b", 1.5, 2.5, ["black_and_white.slang"])
    assert d["master_passes"] == ["passthrough.slang"] and d["errors"] == []


def test_timeline_preview_composites_the_layers(eng):
    spec = timeline(
        layers=[LayerSpec(id="a"), LayerSpec(id="b", opacity=0.5)],
        clips=[
            ClipSpec(id="x", layer="a", offset_sec=0, input=proc(1.0, "colorbars")),
            ClipSpec(id="y", layer="b", offset_sec=0.5, input=proc(0.5, "gradient")),
        ],
    )
    png, meta = eng.render_preview(spec, time_sec=0.7)
    assert meta["timeline"] and meta["clips"] == ["x", "y"] and meta["frame"] == 7
    img = np.asarray(Image.open(io.BytesIO(png)).convert("RGB")).astype(int)
    comp = composite(card(W, H, "colorbars"), card(W, H, "gradient"), 0.5)
    # превью — PNG без альфы: полупрозрачные места тест-карты «запекаются» на чёрную подложку
    flat = np.rint(comp[..., :3].astype(float) * comp[..., 3:4] / 255.0).astype(int)
    assert np.abs(img - flat).max() <= 1

    png, meta = eng.render_preview(spec, time_sec=0.2)
    assert meta["clips"] == ["x"]

    _png, cmeta = eng.render_preview(spec, time_sec=0.7, compare=True)
    assert cmeta["width"] == 2 * W + 6


def test_timeline_preview_of_a_single_clip_uses_clip_local_time(eng):
    spec = timeline(clips=[
        ClipSpec(id="a", input=proc(1.0, "colorbars")),
        ClipSpec(id="b", name="B", input=proc(1.0, "gradient"), passes=[bw()]),
    ])
    png, meta = eng.render_preview(spec, time_sec=0.3, clip="b")
    assert meta["clips"] == ["b"] and meta["time_sec"] == pytest.approx(1.3)
    img = np.asarray(Image.open(io.BytesIO(png)).convert("RGBA")).astype(int)
    assert np.abs(img[..., 0] - img[..., 1]).max() <= 1
    with pytest.raises(Exception, match="не найден"):
        eng.render_preview(spec, clip="zzz")


# ------------------------------------------------------------------------------------- видео --
@pytest.mark.ffmpeg
def test_video_clips_on_two_layers_mix_their_audio(eng, media):
    spec = timeline(
        layers=[LayerSpec(id="a"), LayerSpec(id="b", opacity=0.5)],
        clips=[
            ClipSpec(id="main", layer="a", offset_sec=0, input=MediaInput(kind=InputKind.VIDEO, path=str(media["video"]))),
            ClipSpec(id="over", layer="b", offset_sec=1.0, input=MediaInput(kind=InputKind.VIDEO, path=str(media["video"]))),
        ],
        format="mp4", output_name="two_layer_av", fps=None,
    )
    r = eng.execute(spec)
    assert r.success, r.errors
    v, fmt = stream(r.output_path)
    a, _ = stream(r.output_path, "audio")
    assert a is not None, "звук обоих клипов собран в одну дорожку"
    assert (v["width"], v["height"]) == (320, 180) and r.frames_processed == 72
    assert abs(float(fmt["duration"]) - 3.0) < 0.2


@pytest.mark.ffmpeg
def test_muted_layer_drops_its_audio_but_not_the_picture(eng, media):
    spec = timeline(
        layers=[LayerSpec(id="a", muted=True)],
        clips=[ClipSpec(id="main", layer="a", input=MediaInput(kind=InputKind.VIDEO, path=str(media["video"])))],
        format="mp4", output_name="muted_layer", fps=None,
    )
    r = eng.execute(spec)
    assert r.success, r.errors
    assert stream(r.output_path, "audio")[0] is None and stream(r.output_path)[0] is not None


@pytest.mark.ffmpeg
def test_cutting_a_video_in_two_is_lossless_at_the_cut(eng, media):
    src = str(media["video"])

    def video(start=0.0, end=None, **kw):
        return MediaInput(kind=InputKind.VIDEO, path=src, start_sec=start, end_sec=end, **kw)

    whole = eng.execute(timeline(clips=[ClipSpec(id="w", input=video())], output_name="cut_whole", fps=None))
    halves = eng.execute(timeline(
        clips=[ClipSpec(id="h1", offset_sec=0, input=video(0.0, 1.0)), ClipSpec(id="h2", offset_sec=1.0, input=video(1.0, 2.0))],
        output_name="cut_halves", fps=None,
    ))
    assert whole.success and halves.success, (whole.errors, halves.errors)
    fa, fb = seq_frames(whole.output_path), seq_frames(halves.output_path)
    assert len(fa) == len(fb) == 48
    worst = max(float(np.abs(a.astype(int) - b.astype(int)).mean()) for a, b in zip(fa, fb))
    assert worst < 1.0, f"кадры нарезанного видео отличаются от целого (средняя ошибка {worst:.2f})"


@pytest.mark.ffmpeg
def test_trimmed_video_clip_has_the_trimmed_duration(eng, media):
    spec = timeline(
        clips=[ClipSpec(id="t", input=MediaInput(kind=InputKind.VIDEO, path=str(media["video"]), start_sec=0.5, end_sec=1.5))],
        format="mp4", output_name="trimmed", fps=None,
    )
    r = eng.execute(spec)
    assert r.success, r.errors
    assert r.frames_processed == 24 and abs(r.duration_sec - 1.0) < 0.05
    assert abs(float(stream(r.output_path)[1]["duration"]) - 1.0) < 0.15
