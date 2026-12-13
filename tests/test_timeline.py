"""Таймлайн со слоями: модель, планирование, нарезка и наложение. Без GPU и ffmpeg — только чистая логика."""

from __future__ import annotations

import numpy as np
import pytest
from pydantic import ValidationError

from jclarity.media.compositor import blank_frame, composite
from jclarity.pipeline import timeline as tl
from jclarity.pipeline.models import (
    BlendMode,
    ClipSpec,
    ExportSpec,
    LayerSpec,
    MediaInput,
    PipelineSpec,
    ShaderPassSpec,
    TimelineMode,
)


def plan(clip_id: str, layer_index: int, offset: float, duration: float, *, kind: str = "procedural", fps: float = 30) -> tl.ClipPlan:
    layer = LayerSpec(id=f"L{layer_index}", name=f"V{layer_index + 1}")
    return tl.ClipPlan(
        index=0, spec=ClipSpec(id=clip_id, input=MediaInput(fps=fps)), layer_index=layer_index, layer=layer, kind=kind,
        path=None, info=None, src_w=64, src_h=36, start=0.0, duration=duration, offset=offset,
    )


# ----------------------------------------------------------------------------------- модель --
def test_classic_spec_is_one_implicit_clip_that_owns_the_passes():
    spec = PipelineSpec(passes=[ShaderPassSpec(id="p1", shader_name="passthrough.slang")])
    assert not spec.is_timeline
    (clip,) = spec.timeline()
    assert [p.id for p in clip.passes] == ["p1"]
    assert spec.master_passes() == []  # в классическом режиме общих проходов нет
    assert [ly.id for ly in spec.layer_specs()] == ["layer_1"]


def test_timeline_spec_passes_become_master_chain():
    spec = PipelineSpec(
        passes=[ShaderPassSpec(id="m", shader_name="blur.slang")],
        layers=[LayerSpec(id="a"), LayerSpec(id="b", opacity=0.5, blend="screen")],
        clips=[ClipSpec(id="c1", layer="a"), ClipSpec(id="c2", layer="b", offset_sec=1.0)],
    )
    assert spec.is_timeline
    assert [p.id for p in spec.master_passes()] == ["m"]
    assert spec.layers[1].blend is BlendMode.SCREEN


@pytest.mark.parametrize(
    "kwargs, fragment",
    [
        (dict(clips=[ClipSpec(id="x"), ClipSpec(id="x")]), "Повторяющийся id клипа"),
        (dict(layers=[LayerSpec(id="a"), LayerSpec(id="a")]), "Повторяющийся id слоя"),
        (dict(layers=[LayerSpec(id="a")], clips=[ClipSpec(id="c", layer="zzz")]), "неизвестный слой"),
        (dict(clips=[ClipSpec(id="c", layer="nope")]), "слои не объявлены"),
    ],
)
def test_timeline_validation_errors_are_explained(kwargs, fragment):
    with pytest.raises(ValidationError) as ei:
        PipelineSpec(**kwargs)
    assert fragment in str(ei.value)


def test_layer_opacity_is_bounded():
    with pytest.raises(ValidationError):
        LayerSpec(opacity=1.5)


def test_spec_roundtrips_through_json():
    spec = PipelineSpec(
        layers=[LayerSpec(id="a", muted=True, locked=True)],
        clips=[ClipSpec(id="c", layer="a", offset_sec=2.5, name="intro")],
        export=ExportSpec(timeline_mode="separate", frame_at_sec=1.0),
    )
    again = PipelineSpec.model_validate_json(spec.model_dump_json())
    assert again == spec
    assert again.export.timeline_mode is TimelineMode.SEPARATE


# ------------------------------------------------------------------------------------ позиции --
def test_offsets_append_after_previous_clip_on_the_same_layer():
    a, b, c = ClipSpec(id="a"), ClipSpec(id="b"), ClipSpec(id="c")
    assert tl.resolve_offsets([(a, 0, 2.0), (b, 0, 3.0), (c, 0, 1.0)]) == [0.0, 2.0, 5.0]


def test_offsets_layers_are_independent_and_explicit_offsets_win():
    a, b, c = ClipSpec(id="a"), ClipSpec(id="b", offset_sec=1.5), ClipSpec(id="c")
    # a — слой 0; b — слой 1 с явной позицией; c — слой 0, встаёт после a
    assert tl.resolve_offsets([(a, 0, 2.0), (b, 1, 1.0), (c, 0, 1.0)]) == [0.0, 1.5, 2.0]


def test_overlap_on_one_layer_is_reported_but_other_layers_may_overlap():
    a, b = plan("a", 0, 0.0, 2.0), plan("b", 0, 1.0, 2.0)
    problems = tl.find_overlaps([a, b])
    assert len(problems) == 1 and "«a»" in problems[0] and "«b»" in problems[0] and "пересекаются" in problems[0]
    assert tl.find_overlaps([a, plan("b", 1, 1.0, 2.0)]) == []
    assert tl.find_overlaps([plan("a", 0, 0.0, 1.0), plan("b", 0, 1.0, 1.0)]) == []  # впритык — не пересечение


# ------------------------------------------------------------------------------------ кадры --
def test_frame_ranges_do_not_accumulate_rounding_error():
    fps = 24.0
    # 10 клипов по 1/3 с: суммарно ровно 3⅓ с → 80 кадров, как у одного клипа такой же длины
    plans = [plan(f"c{i}", 0, i / 3, 1 / 3, fps=fps) for i in range(10)]
    total = tl.finalize(plans, fps)
    assert total == tl.frame_edge(10 / 3, fps) == 80
    assert sum(p.frames for p in plans) == 80
    assert all(a.end_frame == b.first_frame for a, b in zip(plans, plans[1:]))


def test_gap_has_no_frames_and_total_covers_the_last_clip():
    a, b = plan("a", 0, 0.0, 1.0), plan("b", 0, 3.0, 1.0)
    assert tl.finalize([a, b], 10.0) == 40
    assert (a.first_frame, a.end_frame, b.first_frame, b.end_frame) == (0, 10, 30, 40)
    assert tl.active_at([a, b], 15) == []
    assert tl.active_at([a, b], 35) == [b]


def test_active_clips_are_ordered_bottom_to_top():
    top, bottom = plan("top", 2, 0.0, 1.0), plan("bottom", 0, 0.0, 1.0)
    tl.finalize([top, bottom], 10.0)
    assert [p.spec.id for p in tl.active_at([top, bottom], 0)] == ["bottom", "top"]


def test_legacy_single_clip_keeps_v02_rounding():
    still = plan("s", 0, 0.0, 0.45, kind="image", fps=10)
    assert tl.finalize([still], 10.0, legacy_single=True) == 4  # round(4.5) — как раньше
    video = plan("v", 0, 0.0, 0.45, kind="video", fps=10)
    assert tl.finalize([video], 10.0, legacy_single=True) == 5  # ceil


def test_locate_picks_the_topmost_clip():
    low, high = plan("low", 0, 0.0, 4.0), plan("high", 1, 1.0, 1.0)
    hit = tl.locate([low, high], 1.5)
    assert hit is not None and hit[0].spec.id == "high" and hit[1] == pytest.approx(0.5)
    assert tl.locate([low, high], 1.5, layer_index=0)[0].spec.id == "low"
    assert tl.locate([low, high], 9.0) is None


# ------------------------------------------------------------------------------------ нарезка --
def test_split_video_clip_shares_the_source_and_splits_the_range():
    clip = ClipSpec(id="v", input=MediaInput(kind="video", path="a.mp4", start_sec=2.0, end_sec=6.0), passes=[ShaderPassSpec(id="p", shader_name="blur.slang")])
    a, b = tl.split_clip(clip, 1.5, kind="video", duration=4.0, new_id="v_2", offset=10.0)
    assert (a.input.start_sec, a.input.end_sec) == (2.0, 3.5)
    assert (b.input.start_sec, b.input.end_sec) == (3.5, 6.0)
    assert (a.offset_sec, b.offset_sec) == (10.0, 11.5)  # вторая половина — сразу за первой
    assert b.id == "v_2" and a.id == "v"
    b.passes[0].params["x"] = 1  # цепочки независимы
    assert "x" not in a.passes[0].params and "x" not in clip.passes[0].params


def test_split_still_clip_splits_duration_and_keeps_time_continuous():
    clip = ClipSpec(id="s", input=MediaInput(kind="procedural", duration_sec=4.0, start_sec=1.0))
    a, b = tl.split_clip(clip, 1.0, kind="procedural", duration=4.0, new_id="s_2", offset=0.0)
    assert (a.input.duration_sec, b.input.duration_sec) == (1.0, 3.0)
    assert (a.input.start_sec, b.input.start_sec) == (1.0, 2.0)  # u_time не прыгает на границе


@pytest.mark.parametrize("at", [0.0, 0.01, 3.99, 4.0])
def test_split_too_close_to_the_edge_is_refused(at):
    clip = ClipSpec(id="v", input=MediaInput(kind="video", path="a.mp4", end_sec=4.0))
    with pytest.raises(ValueError, match="близко к краю"):
        tl.split_clip(clip, at, kind="video", duration=4.0, new_id="v_2", offset=0.0)


def test_unique_id_and_file_stems():
    assert tl.unique_id({"c", "c_2"}, "c") == "c_3"
    assert tl.unique_id({"clip_2"}, "clip_2") == "clip_3"  # суффикс не наслаивается: clip_2_2 → clip_3
    p = plan("c1", 0, 0, 1)
    p.spec.name = "Закат / sunset!"
    assert tl.clip_file_stem("render", 2, p) == "render_03_Закат_sunset"
    p.spec.name = ""
    assert tl.clip_file_stem("render", 0, p) == "render_01_c1"


# ---------------------------------------------------------------------------------- композитор --
def px(r, g, b, a=255, shape=(2, 2)):
    out = np.zeros((*shape, 4), np.uint8)
    out[...] = (r, g, b, a)
    return out


def test_first_layer_is_returned_untouched():
    src = px(10, 20, 30)
    assert composite(None, src) is src


def test_first_layer_with_opacity_only_scales_alpha():
    out = composite(None, px(10, 20, 30), 0.5)
    assert out[0, 0].tolist() == [10, 20, 30, 128]


def test_opaque_normal_layer_covers_everything_below_without_copying():
    top = px(200, 0, 0)
    assert composite(px(0, 0, 255), top) is top


def test_opacity_mixes_with_the_layer_below():
    out = composite(px(0, 0, 200), px(200, 0, 0), 0.5)
    assert out[0, 0].tolist() == [100, 0, 100, 255]


def test_alpha_of_the_layer_is_respected():
    out = composite(px(0, 0, 200), px(200, 0, 0, a=128))  # ≈ 50 % прозрачности
    assert abs(int(out[0, 0, 0]) - 100) <= 1 and abs(int(out[0, 0, 2]) - 100) <= 1 and out[0, 0, 3] == 255


def test_transparent_backdrop_keeps_the_color_of_the_layer():
    out = composite(blank_frame(2, 2), px(40, 80, 120, a=100))
    assert out[0, 0].tolist() == [40, 80, 120, 100]


def test_zero_opacity_hides_the_layer():
    below = px(1, 2, 3)
    assert composite(below, px(255, 255, 255), 0.0) is below


@pytest.mark.parametrize(
    "mode, expected",
    [
        ("add", (200, 200, 200)),
        ("multiply", (100 * 100 // 255, 100 * 100 // 255, 100 * 100 // 255)),
        ("screen", (255 - (255 - 100) * (255 - 100) // 255,) * 3),
    ],
)
def test_blend_modes_over_an_opaque_backdrop(mode, expected):
    out = composite(px(100, 100, 100), px(100, 100, 100), 1.0, mode)
    assert all(abs(int(v) - e) <= 1 for v, e in zip(out[0, 0, :3], expected)), out[0, 0]


def test_unknown_blend_mode_is_rejected():
    with pytest.raises(ValueError, match="Неизвестный режим"):
        composite(px(0, 0, 0), px(0, 0, 0), 1.0, "dissolve")


def test_composite_does_not_mutate_its_inputs():
    below, above = px(10, 10, 10), px(200, 200, 200, a=90)
    b0, a0 = below.copy(), above.copy()
    composite(below, above, 0.7, "screen")
    assert np.array_equal(below, b0) and np.array_equal(above, a0)
