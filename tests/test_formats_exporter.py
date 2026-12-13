"""Реестр форматов и построение команд ffmpeg (без запуска ffmpeg)."""

from pathlib import Path

import pytest

from jclarity.media.exporter import build_ffmpeg_command, safe_stem, unique_path
from jclarity.media.formats import ExportFormat, format_ids, get_format, list_formats
from jclarity.pipeline.models import ExportSpec


def test_all_formats_declared_and_aliases():
    assert set(format_ids()) == {f.value for f in ExportFormat}
    assert len(format_ids()) >= 16
    assert ExportFormat("JPEG") is ExportFormat.JPG and ExportFormat("h265") is ExportFormat.MP4_H265
    assert ExportFormat(".mkv") is ExportFormat.MKV_FFV1 and ExportFormat("prores4444") is ExportFormat.MOV_PRORES4444
    for legacy in ("png", "mp4", "mov"):                 # форматы версии 0.1 по-прежнему работают
        assert ExportFormat(legacy).value == legacy


def test_availability_reflects_encoders():
    fake = {f.id: f for f in list_formats("/definitely/not/ffmpeg")}
    assert fake["png"].available and not fake["mp4"].available and "FFmpeg" in fake["mp4"].unavailable_reason


@pytest.mark.parametrize("fmt,expected", [
    ("mp4", ["libx264", "yuv420p", "+faststart", "bt709"]),
    ("mp4_h265", ["libx265", "hvc1"]),
    ("mov", ["prores_ks", "yuv422p10le", "-profile:v", "3"]),
    ("mov_prores4444", ["yuva444p10le", "-alpha_bits"]),
    ("mov_h264", ["libx264"]),
    ("webm", ["libvpx-vp9", "yuva420p", "-auto-alt-ref"]),
    ("mkv_ffv1", ["ffv1", "format=bgra"]),
    ("gif", ["palettegen", "paletteuse", "-loop"]),
    ("apng", ["apng"]),
    ("webp_anim", ["libwebp_anim"]),
])
def test_ffmpeg_command_per_format(fmt, expected):
    spec = get_format(fmt, "ffmpeg")
    cmd = build_ffmpeg_command("ffmpeg", spec, ExportSpec(format=fmt), Path("out.bin"), 640, 360, 30)
    joined = " ".join(cmd)
    for token in expected:
        assert token in joined, (token, joined)
    assert "-s 640x360" in joined and "rawvideo" in joined and cmd[-1] == "out.bin"


def test_audio_mapping_and_trim():
    spec = get_format("mp4", "ffmpeg")
    cmd = build_ffmpeg_command("ffmpeg", spec, ExportSpec(format="mp4"), Path("o.mp4"), 320, 180, 24, audio_src=Path("src.mp4"), audio_start=1.5, audio_duration=2.0)
    j = " ".join(cmd)
    assert "-ss 1.500000 -t 2.000000 -i src.mp4" in j and "1:a:0?" in j and "-c:a aac" in j and "-shortest" in j
    no_audio = build_ffmpeg_command("ffmpeg", spec, ExportSpec(format="mp4", preserve_audio=False), Path("o.mp4"), 320, 180, 24, audio_src=Path("src.mp4"))
    assert "src.mp4" not in " ".join(no_audio)


def test_names_are_safe_and_unique(tmp_path):
    assert safe_stem("../../etc/passwd") == "passwd"
    assert safe_stem("my video?.mp4") == "my video_"
    assert safe_stem("") == "jclarity_render"
    first = unique_path(tmp_path, "x", ".png", overwrite=False)
    first.write_bytes(b"1")
    assert unique_path(tmp_path, "x", ".png", overwrite=False).name == "x_001.png"
    assert unique_path(tmp_path, "x", ".png", overwrite=True).name == "x.png"


def test_export_spec_is_backward_compatible_and_validated():
    legacy = ExportSpec.model_validate({"format": "mp4", "output_name": "a", "fps": 30, "preserve_audio": True, "quality_crf": 18})
    assert legacy.format is ExportFormat.MP4 and legacy.preset == "medium"
    assert ExportSpec(preset="bogus").preset == "medium" and ExportSpec(background="red").background == "#000000"
