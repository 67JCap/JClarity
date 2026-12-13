"""Экспорт результата: единый интерфейс «приёмников кадров» для изображений, анимаций, видео и ZIP-последовательностей.

* ``build_ffmpeg_command`` — чистая функция (легко тестируется), строит команду для любого видеоформата.
* ``open_sink`` — возвращает объект с методами ``write(frame)`` / ``close()`` / ``abort()``.

Цвет: при конвертации RGB→YUV явно указывается матрица BT.709 и записываются теги colorspace —
иначе плееры показывают цвета слегка иначе, чем превью.
"""

from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path
from typing import Protocol

import numpy as np
from PIL import Image

from jclarity.media.ffmpeg_io import FfmpegError, FfmpegWriter, _need_ffmpeg
from jclarity.media.formats import FormatSpec
from jclarity.pipeline.models import ExportSpec

_BT709_TAGS = ["-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv"]
_YUV_CONVERT = "scale=out_color_matrix=bt709:out_range=tv"
_EVEN_PAD = "pad=ceil(iw/2)*2:ceil(ih/2)*2"


# --------------------------------------------------------------------------------- имена --
_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe_stem(name: str, default: str = "jclarity_render") -> str:
    stem = Path(name.replace("\\", "/")).name
    stem = Path(stem).stem if Path(stem).suffix.lower() in _KNOWN_SUFFIXES else stem
    stem = _BAD_CHARS.sub("_", stem).strip(" .")
    return stem[:120] or default


_KNOWN_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".tiff", ".tif", ".bmp", ".gif", ".apng", ".mp4", ".mov", ".webm", ".mkv", ".zip"}


def unique_path(directory: Path, stem: str, extension: str, overwrite: bool) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{stem}{extension}"
    if overwrite or not path.exists():
        return path
    n = 1
    while True:
        cand = directory / f"{stem}_{n:03d}{extension}"
        if not cand.exists():
            return cand
        n += 1


def parse_hex_color(value: str) -> tuple[int, int, int]:
    try:
        v = value.lstrip("#")
        return int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16)
    except (ValueError, IndexError):
        return 0, 0, 0


# --------------------------------------------------------------------------- команда ffmpeg --
def _vp9_crf(crf: int) -> int:
    return max(0, min(63, round(crf * 1.4 + 6)))


def build_ffmpeg_command(
    ffmpeg: str,
    fmt: FormatSpec,
    export: ExportSpec,
    output_path: Path,
    width: int,
    height: int,
    fps: float,
    *,
    audio_src: Path | None = None,
    audio_start: float = 0.0,
    audio_duration: float | None = None,
    keep_alpha: bool | None = None,
) -> list[str]:
    """Команда ffmpeg: RGBA-кадры по stdin → файл формата ``fmt``."""
    alpha = fmt.alpha if keep_alpha is None else (keep_alpha and fmt.alpha)
    cmd: list[str] = [
        ffmpeg, "-y", "-v", "error", "-nostdin",
        "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{width}x{height}", "-framerate", f"{fps:g}", "-i", "-",
    ]
    with_audio = bool(audio_src) and fmt.audio and export.preserve_audio
    if with_audio:
        if audio_start > 0:
            cmd += ["-ss", f"{audio_start:.6f}"]
        if audio_duration:
            cmd += ["-t", f"{audio_duration:.6f}"]
        cmd += ["-i", str(audio_src)]
        cmd += ["-map", "0:v:0", "-map", "1:a:0?"]

    fid = fmt.id
    crf = export.quality_crf
    if fid in ("mp4", "mov_h264"):
        cmd += ["-vf", f"{_EVEN_PAD},{_YUV_CONVERT},format=yuv420p", "-c:v", "libx264", "-preset", export.preset,
                "-crf", str(crf), *_BT709_TAGS, "-movflags", "+faststart"]
        if with_audio:
            cmd += ["-c:a", "aac", "-b:a", "192k"]
    elif fid == "mp4_h265":
        cmd += ["-vf", f"{_EVEN_PAD},{_YUV_CONVERT},format=yuv420p", "-c:v", "libx265", "-preset", export.preset,
                "-crf", str(min(51, crf + 5)), "-tag:v", "hvc1", "-x265-params", "log-level=error", *_BT709_TAGS,
                "-movflags", "+faststart"]
        if with_audio:
            cmd += ["-c:a", "aac", "-b:a", "192k"]
    elif fid == "mov":
        cmd += ["-vf", f"{_YUV_CONVERT},format=yuv422p10le", "-c:v", "prores_ks", "-profile:v", "3", "-vendor", "apl0",
                *_BT709_TAGS]
        if with_audio:
            cmd += ["-c:a", "pcm_s16le"]
    elif fid == "mov_prores4444":
        pix = "yuva444p10le" if alpha else "yuv444p10le"
        cmd += ["-vf", f"{_YUV_CONVERT},format={pix}", "-c:v", "prores_ks", "-profile:v", "4", "-vendor", "apl0",
                *(["-alpha_bits", "16"] if alpha else []), *_BT709_TAGS]
        if with_audio:
            cmd += ["-c:a", "pcm_s16le"]
    elif fid == "webm":
        pix = "yuva420p" if alpha else "yuv420p"
        cmd += ["-vf", f"{_EVEN_PAD},{_YUV_CONVERT},format={pix}", "-c:v", "libvpx-vp9", "-b:v", "0", "-crf", str(_vp9_crf(crf)),
                "-row-mt", "1", "-deadline", "good", "-cpu-used", "4", *(["-auto-alt-ref", "0"] if alpha else []), *_BT709_TAGS]
        if with_audio:
            cmd += ["-c:a", "libopus", "-b:a", "128k"]
    elif fid == "mkv_ffv1":
        cmd += ["-vf", "format=bgra" if alpha else "format=bgr0", "-c:v", "ffv1", "-level", "3", "-coder", "1",
                "-context", "1", "-g", "1", "-slicecrc", "1"]
        if with_audio:
            cmd += ["-c:a", "flac"]
    elif fid == "gif":
        trans = ":reserve_transparent=1" if alpha else ""
        pal_use = ":alpha_threshold=128" if alpha else ""
        cmd += ["-vf",
                f"fps={fps:g},split[s0][s1];[s0]palettegen=max_colors=256:stats_mode=diff{trans}[p];"
                f"[s1][p]paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle{pal_use}",
                "-loop", str(export.loop), "-f", "gif"]
    elif fid == "apng":
        cmd += ["-c:v", "apng", "-plays", str(export.loop), "-pix_fmt", "rgba", "-f", "apng"]
    elif fid == "webp_anim":
        cmd += ["-c:v", "libwebp_anim", "-lossless", "1" if export.lossless else "0", "-q:v", str(export.quality),
                "-loop", str(export.loop), "-f", "webp"]
    else:
        raise FfmpegError(f"Формат «{fid}» не кодируется через ffmpeg.")

    if with_audio:
        cmd += ["-shortest"]
    cmd.append(str(output_path))
    return cmd


# ------------------------------------------------------------------------------- приёмники --
class FrameSink(Protocol):
    output_path: Path

    def write(self, frame: np.ndarray) -> None: ...
    def close(self) -> list[Path]: ...
    def abort(self) -> None: ...


def save_image(frame: np.ndarray, path: Path, fmt_id: str, export: ExportSpec) -> None:
    im = Image.fromarray(np.ascontiguousarray(frame), "RGBA")
    if fmt_id == "png":
        im.save(path, "PNG", compress_level=6)
    elif fmt_id == "jpg":
        q = export.quality
        im.convert("RGB").save(path, "JPEG", quality=q, subsampling=0 if q >= 90 else 2, optimize=True)
    elif fmt_id == "webp":
        im.save(path, "WEBP", quality=export.quality, lossless=export.lossless, method=4)
    elif fmt_id == "tiff":
        try:
            im.save(path, "TIFF", compression="tiff_adobe_deflate")
        except Exception:
            im.save(path, "TIFF")
    elif fmt_id == "bmp":
        im.convert("RGB").save(path, "BMP")
    else:
        raise ValueError(f"Неизвестный формат изображения: {fmt_id}")


class ImageSink:
    """Одиночное изображение: сохраняется первый записанный кадр."""

    def __init__(self, fmt: FormatSpec, export: ExportSpec, output_path: Path) -> None:
        self.fmt, self.export, self.output_path = fmt, export, output_path
        self._frame: np.ndarray | None = None

    def write(self, frame: np.ndarray) -> None:
        if self._frame is None:
            self._frame = np.array(frame, copy=True)

    def close(self) -> list[Path]:
        if self._frame is None:
            raise FfmpegError("Нет кадра для сохранения.")
        save_image(self._frame, self.output_path, self.fmt.id, self.export)
        return [self.output_path]

    def abort(self) -> None:
        self.output_path.unlink(missing_ok=True)


class ZipSequenceSink:
    """PNG-кадры упаковываются в ZIP на лету (без временных файлов)."""

    def __init__(self, stem: str, output_path: Path) -> None:
        self.stem, self.output_path = stem, output_path
        self._zip = zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_STORED, allowZip64=True)
        self._n = 0

    def write(self, frame: np.ndarray) -> None:
        buf = io.BytesIO()
        Image.fromarray(np.ascontiguousarray(frame), "RGBA").save(buf, "PNG", compress_level=3)
        self._zip.writestr(f"{self.stem}_{self._n:05d}.png", buf.getvalue())
        self._n += 1

    def close(self) -> list[Path]:
        self._zip.close()
        return [self.output_path]

    def abort(self) -> None:
        try:
            self._zip.close()
        finally:
            self.output_path.unlink(missing_ok=True)


class FfmpegSink:
    def __init__(self, command: list[str], output_path: Path) -> None:
        self.output_path = output_path
        self.command = command
        self._writer = FfmpegWriter(command, output_path)

    def write(self, frame: np.ndarray) -> None:
        self._writer.write(frame)

    def close(self) -> list[Path]:
        self._writer.close()
        return [self.output_path]

    def abort(self) -> None:
        self._writer.abort()


def open_sink(
    fmt: FormatSpec,
    export: ExportSpec,
    output_path: Path,
    width: int,
    height: int,
    fps: float,
    *,
    audio_src: Path | None = None,
    audio_start: float = 0.0,
    audio_duration: float | None = None,
    ffmpeg: str | None = None,
) -> FrameSink:
    if fmt.backend == "pillow":
        return ImageSink(fmt, export, output_path)
    if fmt.backend == "zip":
        return ZipSequenceSink(output_path.stem, output_path)
    cmd = build_ffmpeg_command(
        _need_ffmpeg(ffmpeg), fmt, export, output_path, width, height, fps,
        audio_src=audio_src, audio_start=audio_start, audio_duration=audio_duration,
    )
    return FfmpegSink(cmd, output_path)
