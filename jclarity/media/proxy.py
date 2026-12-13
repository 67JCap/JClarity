"""Прокси-превью для файлов, которые браузер не умеет показывать (ProRes .mov, HEVC, TIFF, анимированный GIF …).

Оригинал не меняется и обрабатывается в исходном качестве; прокси нужен только для окна предпросмотра.
"""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

from PIL import Image

from jclarity.media.ffmpeg_io import FfmpegError, _need_ffmpeg
from jclarity.media.probe import MediaInfo
from jclarity.tools_locator import SUBPROCESS_FLAGS


def _key(path: Path, extra: str) -> str:
    st = path.stat()
    return hashlib.sha1(f"{path.resolve()}|{st.st_size}|{st.st_mtime_ns}|{extra}".encode()).hexdigest()[:20]


def ensure_proxy(path: Path, info: MediaInfo, proxy_dir: Path, max_height: int = 720) -> Path:
    """Возвращает путь к браузер-совместимой копии (PNG для изображений, MP4/H.264 для видео)."""
    proxy_dir.mkdir(parents=True, exist_ok=True)
    if info.kind == "image":
        out = proxy_dir / f"{_key(path, 'img')}.png"
        if not out.exists():
            from jclarity.pipeline.engine import load_image_rgba

            Image.fromarray(load_image_rgba(path), "RGBA").save(out, "PNG", compress_level=3)
        return out

    out = proxy_dir / f"{_key(path, f'vid{max_height}')}.mp4"
    if out.exists():
        return out
    ffmpeg = _need_ffmpeg()
    tmp = out.with_suffix(".part.mp4")
    vf = f"scale='min(1280,iw)':-2:flags=bicubic,format=yuv420p"
    cmd = [ffmpeg, "-y", "-v", "error", "-nostdin", "-i", str(path), "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "23"]
    cmd += ["-c:a", "aac", "-b:a", "128k"] if info.has_audio and not info.animated else ["-an"]
    cmd += ["-movflags", "+faststart", "-f", "mp4", str(tmp)]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=SUBPROCESS_FLAGS, timeout=1800)
    if proc.returncode != 0 or not tmp.exists():
        tmp.unlink(missing_ok=True)
        raise FfmpegError(f"Не удалось подготовить превью: {(proc.stderr or '').strip()[-600:]}")
    tmp.replace(out)
    return out
