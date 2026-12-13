"""Ленты кадров для таймлайна: одна JPEG-картинка из ``count`` миниатюр одинакового размера, выложенных в ряд.

Клипы на таймлайне показывают нужный участок ленты (CSS ``background-position``), поэтому на каждый исходный файл
хватает одной ленты, сколько бы раз его ни нарезали. Кадры берутся «быстрой» перемотой (``-ss`` перед ``-i``) —
время генерации почти не зависит от длины видео. Готовые ленты кэшируются на диске.
"""

from __future__ import annotations

import hashlib
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from PIL import Image

from jclarity.media.ffmpeg_io import SUBPROCESS_FLAGS, FfmpegError
from jclarity.media.probe import MediaInfo
from jclarity.tools_locator import find_ffmpeg

MAX_COUNT = 80
ASPECT = 16 / 9  # все миниатюры 16:9 с обрезкой по центру — так проще нарезать ленту на плитки


def tile_width(height: int) -> int:
    return max(2, round(height * ASPECT / 2) * 2)


def _cache_key(path: Path, count: int, height: int) -> str:
    st = path.stat()
    raw = f"{path.resolve()}|{st.st_mtime_ns}|{st.st_size}|{count}|{height}|v1"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def _grab(ffmpeg: str, path: Path, at: float, w: int, h: int) -> np.ndarray:
    vf = f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}"
    cmd = [ffmpeg, "-v", "error", "-nostdin", "-ss", f"{max(0.0, at):.3f}", "-i", str(path), "-frames:v", "1",
           "-vf", vf, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    proc = subprocess.run(cmd, capture_output=True, creationflags=SUBPROCESS_FLAGS, timeout=60)
    if len(proc.stdout) < w * h * 3:
        return np.zeros((h, w, 3), dtype=np.uint8)  # кадра на этой позиции нет (конец файла) — тёмная плитка
    return np.frombuffer(proc.stdout[: w * h * 3], dtype=np.uint8).reshape(h, w, 3)


def _image_tile(path: Path, w: int, h: int) -> np.ndarray:
    from jclarity.pipeline.engine import load_image_rgba  # локально: engine тянет тяжёлые зависимости

    rgba = load_image_rgba(path)
    im = Image.fromarray(rgba, "RGBA")
    bg = Image.new("RGB", im.size, (24, 24, 28))
    bg.paste(im, mask=im.getchannel("A"))
    scale = max(w / bg.width, h / bg.height)
    bg = bg.resize((max(w, round(bg.width * scale)), max(h, round(bg.height * scale))), Image.Resampling.LANCZOS)
    x0, y0 = (bg.width - w) // 2, (bg.height - h) // 2
    return np.asarray(bg.crop((x0, y0, x0 + w, y0 + h)), dtype=np.uint8)


def build_filmstrip(path: Path, info: MediaInfo, out_dir: Path, *, count: int = 24, height: int = 54) -> tuple[Path, int, int]:
    """Возвращает ``(файл ленты, число плиток, ширина плитки)``. Для изображения лента — одна плитка."""
    height = max(16, min(int(height), 240))
    w = tile_width(height)
    count = 1 if info.kind == "image" else max(1, min(int(count), MAX_COUNT))
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{_cache_key(path, count, height)}.jpg"
    if out.is_file():
        return out, count, w

    if info.kind == "image":
        tiles = [_image_tile(path, w, height)]
    else:
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            raise FfmpegError("FFmpeg не найден — он нужен для миниатюр видео.")
        dur = max(0.0, float(info.duration_sec or 0.0))
        # Кадр из середины своего отрезка — так миниатюра лучше отражает участок, чем самый первый кадр
        times = [dur * (i + 0.5) / count for i in range(count)]
        with ThreadPoolExecutor(max_workers=4) as pool:
            tiles = list(pool.map(lambda t: _grab(ffmpeg, path, t, w, height), times))

    strip = np.concatenate(tiles, axis=1)
    tmp = out.with_suffix(".tmp.jpg")
    Image.fromarray(strip, "RGB").save(tmp, "JPEG", quality=72, optimize=True)
    tmp.replace(out)
    return out, count, w
