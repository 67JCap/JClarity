"""Определение типа и параметров медиафайлов.

``sniff_kind`` смотрит на *сигнатуру* файла (magic bytes), а не только на расширение: переименованный
``photo.mp4`` → ``photo.png`` всё равно будет распознан правильно. Это основа автоопределения
типа при drag & drop.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from jclarity.tools_locator import SUBPROCESS_FLAGS, find_ffmpeg, find_ffprobe

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".jfif", ".webp", ".bmp", ".gif", ".tif", ".tiff", ".ico", ".avif", ".heic", ".heif"}
VIDEO_EXTENSIONS = {
    ".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi", ".wmv", ".flv", ".mpg", ".mpeg", ".ts", ".mts", ".m2ts",
    ".ogv", ".3gp", ".3g2", ".mxf", ".qt",
}
SHADER_EXTENSIONS = {".slang", ".glsl", ".frag", ".fs"}
PIPELINE_EXTENSIONS = {".json"}

# Видеокодеки, которые, как правило, умеет проигрывать <video> в браузере.
_WEB_CODECS = {"h264", "vp8", "vp9", "av1"}
_WEB_PIX_FMTS = {"yuv420p", "yuvj420p", "yuva420p", ""}

MediaKind = Literal["image", "video", "unknown"]


class MediaInfo(BaseModel):
    kind: MediaKind = "unknown"
    path: str = ""
    name: str = ""
    size_bytes: int = 0
    width: int = 0
    height: int = 0
    fps: float = 0.0
    duration_sec: float = 0.0
    frame_count: int = 0
    has_audio: bool = False
    video_codec: str = ""
    audio_codec: str = ""
    container: str = ""
    pix_fmt: str = ""
    color_space: str = ""
    rotation: int = 0
    has_alpha: bool = False
    animated: bool = False
    browser_playable: bool = True
    mime: str = ""
    note: str = ""


# ----------------------------------------------------------------------------- sniffing --
def _read_head(path: Path, n: int = 64) -> bytes:
    try:
        with path.open("rb") as f:
            return f.read(n)
    except OSError:
        return b""


def sniff_kind(path: Path) -> MediaKind:
    """Тип файла по сигнатуре; если сигнатура неизвестна — по расширению."""
    head = _read_head(path)
    ext = path.suffix.lower()
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image"
    if head.startswith(b"\xff\xd8\xff"):
        return "image"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "image"  # анимированный GIF уточняется в probe_media()
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image"
    if head[:2] == b"BM" and ext in ("", ".bmp", ".dib"):
        return "image"
    if head[:4] in (b"II*\x00", b"MM\x00*"):
        return "image"
    if head[:4] == b"\x00\x00\x01\x00":
        return "image"  # ICO
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in (b"avif", b"avis", b"heic", b"heix", b"mif1", b"msf1", b"heim", b"heis"):
            return "image"
        return "video"  # mp4 / mov / 3gp / m4v
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "video"  # Matroska / WebM
    if head[:4] == b"RIFF" and head[8:12] == b"AVI ":
        return "video"
    if head[:4] == b"OggS":
        return "video" if ext in (".ogv", ".ogg") else "unknown"
    if head[:3] == b"FLV":
        return "video"
    if head[:4] == b"\x00\x00\x01\xba" or head[:4] == b"\x00\x00\x01\xb3":
        return "video"  # MPEG-PS / MPEG-ES
    if head[:1] == b"\x47" and ext in (".ts", ".mts", ".m2ts"):
        return "video"
    if head[:4] == b"\x30\x26\xb2\x75":
        return "video"  # ASF / WMV
    if head[4:8] in (b"moov", b"mdat", b"wide", b"free", b"skip"):
        return "video"  # QuickTime без ftyp
    # Сигнатура неизвестна — доверяем расширению.
    if ext in IMAGE_EXTENSIONS:
        return "image"
    if ext in VIDEO_EXTENSIONS:
        return "video"
    return "unknown"


def classify_by_name(name: str) -> str:
    """Классификация по имени (для drag & drop на стороне сервера): image|video|shader|pipeline|unknown."""
    ext = Path(name).suffix.lower()
    if ext in IMAGE_EXTENSIONS:
        return "image"
    if ext in VIDEO_EXTENSIONS:
        return "video"
    if ext in SHADER_EXTENSIONS:
        return "shader"
    if ext in PIPELINE_EXTENSIONS:
        return "pipeline"
    return "unknown"


# ------------------------------------------------------------------------------- probe --
def _parse_fraction(s: str | None) -> float:
    if not s or s in ("0/0", "N/A"):
        return 0.0
    try:
        if "/" in s:
            a, b = s.split("/", 1)
            return float(a) / float(b) if float(b) else 0.0
        return float(s)
    except ValueError:
        return 0.0


def _to_float(v: object) -> float:
    try:
        return float(v)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0


def _rotation_from_stream(stream: dict) -> int:
    rot = 0
    tags = stream.get("tags") or {}
    if "rotate" in tags:
        try:
            rot = int(float(tags["rotate"]))
        except ValueError:
            rot = 0
    for sd in stream.get("side_data_list") or []:
        if "rotation" in sd:
            try:
                rot = int(float(sd["rotation"]))
            except ValueError:
                pass
    return rot % 360 if rot >= 0 else (360 + rot) % 360


def _probe_video_ffprobe(path: Path, ffprobe: str) -> MediaInfo | None:
    try:
        proc = subprocess.run(
            [ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=False,
            creationflags=SUBPROCESS_FLAGS,
        )
        data = json.loads(proc.stdout or "{}")
    except Exception:
        return None
    streams = data.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")), None)
    if v is None:
        return None
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fmt = data.get("format") or {}
    w, h = int(v.get("width") or 0), int(v.get("height") or 0)
    rot = _rotation_from_stream(v)
    if rot in (90, 270):
        w, h = h, w
    fps = _parse_fraction(v.get("avg_frame_rate")) or _parse_fraction(v.get("r_frame_rate")) or 0.0
    duration = _to_float(v.get("duration")) or _to_float(fmt.get("duration"))
    nb = v.get("nb_frames")
    frames = int(nb) if isinstance(nb, str) and nb.isdigit() else int(round(duration * fps)) if fps and duration else 0
    pix_fmt = v.get("pix_fmt") or ""
    return MediaInfo(
        kind="video",
        width=w,
        height=h,
        fps=round(fps, 4),
        duration_sec=round(duration, 4),
        frame_count=frames,
        has_audio=a is not None,
        video_codec=v.get("codec_name") or "",
        audio_codec=(a or {}).get("codec_name") or "",
        container=(fmt.get("format_name") or ""),
        pix_fmt=pix_fmt,
        color_space=v.get("color_space") or "",
        rotation=rot,
        has_alpha=pix_fmt.startswith(("yuva", "rgba", "bgra", "argb", "abgr", "gbrap", "ya8", "ya16")),
    )


_DUR_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_VID_RE = re.compile(r"Stream #\S+.*?Video:\s*(?P<codec>[\w\-]+)[^\n]*?,\s*(?P<pix>[a-z0-9_]+)[^\n]*?,\s*(?P<w>\d{2,5})x(?P<h>\d{2,5})")
_FPS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*fps")
_ROT_RE = re.compile(r"rotation of (-?\d+(?:\.\d+)?)")


def _probe_video_ffmpeg(path: Path, ffmpeg: str) -> MediaInfo | None:
    """Запасной вариант без ffprobe: разбор вывода ``ffmpeg -i``."""
    try:
        proc = subprocess.run(
            [ffmpeg, "-hide_banner", "-i", str(path)], capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=60, check=False, creationflags=SUBPROCESS_FLAGS,
        )
    except Exception:
        return None
    text = proc.stderr or ""
    vm = _VID_RE.search(text)
    if not vm:
        return None
    dm = _DUR_RE.search(text)
    duration = (int(dm.group(1)) * 3600 + int(dm.group(2)) * 60 + float(dm.group(3))) if dm else 0.0
    fm = _FPS_RE.search(text[vm.start():])
    fps = float(fm.group(1)) if fm else 0.0
    rm = _ROT_RE.search(text)
    rot = int(float(rm.group(1))) % 360 if rm else 0
    w, h = int(vm.group("w")), int(vm.group("h"))
    if rot in (90, 270):
        w, h = h, w
    return MediaInfo(
        kind="video", width=w, height=h, fps=fps, duration_sec=duration,
        frame_count=int(round(duration * fps)) if fps and duration else 0,
        has_audio="Audio:" in text, video_codec=vm.group("codec"), pix_fmt=vm.group("pix"), rotation=rot,
        container="",
    )


def _probe_image(path: Path) -> MediaInfo | None:
    from PIL import Image, ImageOps  # noqa: F401

    try:
        with Image.open(path) as im:
            w, h = im.size
            n_frames = getattr(im, "n_frames", 1)
            orientation = 1
            try:
                orientation = int(im.getexif().get(0x0112, 1))
            except Exception:
                orientation = 1
            if orientation in (5, 6, 7, 8):
                w, h = h, w
            has_alpha = im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info
            return MediaInfo(
                kind="image", width=w, height=h, fps=0.0, duration_sec=0.0, frame_count=n_frames,
                animated=n_frames > 1, has_alpha=has_alpha, mime=Image.MIME.get(im.format or "", ""),
            )
    except Exception:
        return None


def _browser_playable(info: MediaInfo) -> bool:
    if info.kind == "image":
        return (info.mime in ("image/png", "image/jpeg", "image/webp", "image/gif", "image/bmp", "image/avif")
                and not info.animated)
    if info.kind != "video":
        return False
    cont = info.container.lower()
    container_ok = any(c in cont for c in ("mp4", "mov", "webm", "matroska", "m4a", "3gp")) or not cont
    return info.video_codec in _WEB_CODECS and info.pix_fmt in _WEB_PIX_FMTS and container_ok and info.rotation == 0


def probe_media(path: str | Path) -> MediaInfo:
    """Читает параметры файла. Тип определяется по сигнатуре; неизвестный файл → ``kind="unknown"``."""
    p = Path(path)
    if not p.is_file():
        return MediaInfo(kind="unknown", path=str(p), name=p.name, note="Файл не найден")
    size = p.stat().st_size
    kind = sniff_kind(p)
    info: MediaInfo | None = None
    ffmpeg = find_ffmpeg()
    ffprobe = find_ffprobe(None, ffmpeg)

    if kind == "image":
        info = _probe_image(p)
        if info is not None and info.animated and ffmpeg:
            # Анимированный GIF/WebP: обрабатываем как видео.
            vid = (_probe_video_ffprobe(p, ffprobe) if ffprobe else None) or _probe_video_ffmpeg(p, ffmpeg)
            if vid is not None:
                vid.animated = True
                vid.mime = info.mime
                vid.has_alpha = info.has_alpha
                info = vid
    elif kind == "video":
        if ffprobe:
            info = _probe_video_ffprobe(p, ffprobe)
        if info is None and ffmpeg:
            info = _probe_video_ffmpeg(p, ffmpeg)
        if info is None:
            note = "FFmpeg не найден: видео не может быть прочитано." if not ffmpeg else "Не удалось прочитать видеопоток."
            return MediaInfo(kind="unknown", path=str(p), name=p.name, size_bytes=size, note=note)
    else:
        # Последняя попытка: вдруг это изображение с нестандартным заголовком.
        info = _probe_image(p)

    if info is None:
        return MediaInfo(kind="unknown", path=str(p), name=p.name, size_bytes=size, note="Неподдерживаемый формат файла")

    info.path = str(p)
    info.name = p.name
    info.size_bytes = size
    info.browser_playable = _browser_playable(info)
    return info
