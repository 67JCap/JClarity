"""Определение типа файла по СОДЕРЖИМОМУ (основа автоопределения при drag & drop)."""

import pytest

from jclarity.media.probe import classify_by_name, probe_media, sniff_kind
from tests.conftest import HAS_FFMPEG


def test_sniff_by_content_not_extension(media):
    assert sniff_kind(media["png"]) == "image"
    assert sniff_kind(media["png_as_mp4"]) == "image"          # PNG с расширением .mp4
    assert sniff_kind(media["garbage"]) == "unknown"


@pytest.mark.ffmpeg
def test_video_named_png_is_video(media):
    assert sniff_kind(media["video_video_named_png"]) == "video"
    info = probe_media(media["video_video_named_png"])
    assert info.kind == "video" and (info.width, info.height) == (320, 180) and info.has_audio and info.fps == 24.0


def test_exif_orientation_swaps_dimensions(media):
    info = probe_media(media["jpeg_rotated"])
    assert info.kind == "image" and (info.width, info.height) == (180, 320)


def test_garbage_is_unknown_with_a_note(media):
    info = probe_media(media["garbage"])
    assert info.kind == "unknown" and info.note


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg")
def test_video_details(media):
    info = probe_media(media["video"])
    assert info.kind == "video" and info.video_codec == "h264" and info.browser_playable and 1.9 < info.duration_sec < 2.1


def test_classify_by_name():
    assert classify_by_name("a.PNG") == "image" and classify_by_name("b.mov") == "video"
    assert classify_by_name("c.slang") == "shader" and classify_by_name("d.glsl") == "shader"
    assert classify_by_name("e.json") == "pipeline" and classify_by_name("f.bin") == "unknown"
