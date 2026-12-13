"""Реестр форматов вывода и автоматическое определение доступных кодеков ffmpeg.

В UI, REST и MCP форматы берутся отсюда, поэтому список всегда соответствует тому, что
**реально** умеет ваш ffmpeg (например, нет libx265 → «MP4 H.265» помечается недоступным).
"""

from __future__ import annotations

import subprocess
import threading
from enum import Enum
from functools import lru_cache
from typing import Literal

from pydantic import BaseModel, Field

from jclarity.tools_locator import SUBPROCESS_FLAGS, find_ffmpeg


class ExportFormat(str, Enum):
    # Изображения
    PNG = "png"
    JPG = "jpg"
    WEBP = "webp"
    TIFF = "tiff"
    BMP = "bmp"
    # Анимации
    GIF = "gif"
    APNG = "apng"
    WEBP_ANIM = "webp_anim"
    # Видео
    MP4 = "mp4"
    MP4_H265 = "mp4_h265"
    MOV = "mov"
    MOV_PRORES4444 = "mov_prores4444"
    MOV_H264 = "mov_h264"
    WEBM = "webm"
    MKV_FFV1 = "mkv_ffv1"
    # Последовательность кадров
    PNG_SEQ = "png_seq"

    @classmethod
    def _missing_(cls, value: object) -> "ExportFormat | None":
        if isinstance(value, str):
            alias = _ALIASES.get(value.strip().lower().lstrip("."))
            if alias:
                return cls(alias)
        return None


_ALIASES = {
    "jpeg": "jpg",
    "tif": "tiff",
    "h264": "mp4",
    "h265": "mp4_h265",
    "hevc": "mp4_h265",
    "prores": "mov",
    "prores422": "mov",
    "prores4444": "mov_prores4444",
    "vp9": "webm",
    "ffv1": "mkv_ffv1",
    "mkv": "mkv_ffv1",
    "lossless": "mkv_ffv1",
    "zip": "png_seq",
    "sequence": "png_seq",
    "webp_animated": "webp_anim",
    "animated_webp": "webp_anim",
}

Category = Literal["image", "animation", "video", "sequence"]


class FormatSpec(BaseModel):
    id: str
    label: str
    category: Category
    extension: str
    mime: str
    backend: Literal["pillow", "ffmpeg", "zip"]
    encoder: str | None = None  # требуемый ffmpeg-энкодер
    alpha: bool = False  # умеет хранить прозрачность
    audio: bool = False  # умеет хранить звук
    even_dims: bool = False  # требует чётных ширины/высоты (yuv420)
    options: list[str] = Field(default_factory=list)  # какие настройки имеют смысл
    description: str = ""
    available: bool = True
    unavailable_reason: str = ""

    @property
    def is_still(self) -> bool:
        return self.category == "image"


_Q = ["quality"]
_FORMATS: list[FormatSpec] = [
    FormatSpec(id="png", label="PNG", category="image", extension=".png", mime="image/png", backend="pillow", alpha=True,
               options=[], description="Без потерь, поддерживает прозрачность."),
    FormatSpec(id="jpg", label="JPEG", category="image", extension=".jpg", mime="image/jpeg", backend="pillow",
               options=_Q, description="Компактный формат с потерями, без прозрачности."),
    FormatSpec(id="webp", label="WebP", category="image", extension=".webp", mime="image/webp", backend="pillow", alpha=True,
               options=_Q + ["lossless"], description="Современный формат: меньше JPEG/PNG, есть прозрачность."),
    FormatSpec(id="tiff", label="TIFF", category="image", extension=".tiff", mime="image/tiff", backend="pillow", alpha=True,
               options=[], description="Профессиональный формат без потерь."),
    FormatSpec(id="bmp", label="BMP", category="image", extension=".bmp", mime="image/bmp", backend="pillow",
               options=[], description="Несжатый растр без прозрачности."),
    FormatSpec(id="gif", label="GIF (анимация)", category="animation", extension=".gif", mime="image/gif", backend="ffmpeg",
               encoder="gif", alpha=True, options=["fps", "loop"], description="Анимация до 256 цветов; подходит для мессенджеров."),
    FormatSpec(id="apng", label="APNG (анимированный PNG)", category="animation", extension=".apng", mime="image/apng",
               backend="ffmpeg", encoder="apng", alpha=True, options=["fps", "loop"],
               description="Анимация без потерь с полной прозрачностью."),
    FormatSpec(id="webp_anim", label="WebP (анимация)", category="animation", extension=".webp", mime="image/webp",
               backend="ffmpeg", encoder="libwebp_anim", alpha=True, options=["fps", "loop", "quality"],
               description="Лёгкая анимация с прозрачностью."),
    FormatSpec(id="mp4", label="MP4 · H.264", category="video", extension=".mp4", mime="video/mp4", backend="ffmpeg",
               encoder="libx264", audio=True, even_dims=True, options=["fps", "crf", "preset", "audio"],
               description="Универсальное видео, воспроизводится везде."),
    FormatSpec(id="mp4_h265", label="MP4 · H.265 (HEVC)", category="video", extension=".mp4", mime="video/mp4",
               backend="ffmpeg", encoder="libx265", audio=True, even_dims=True, options=["fps", "crf", "preset", "audio"],
               description="Файл вдвое меньше H.264 при том же качестве."),
    FormatSpec(id="mov", label="MOV · ProRes 422 HQ", category="video", extension=".mov", mime="video/quicktime",
               backend="ffmpeg", encoder="prores_ks", audio=True, options=["fps", "audio"],
               description="Монтажный кодек (DaVinci, Premiere, Final Cut)."),
    FormatSpec(id="mov_prores4444", label="MOV · ProRes 4444 (с альфой)", category="video", extension=".mov",
               mime="video/quicktime", backend="ffmpeg", encoder="prores_ks", alpha=True, audio=True, options=["fps", "audio"],
               description="ProRes с прозрачностью для композитинга."),
    FormatSpec(id="mov_h264", label="MOV · H.264", category="video", extension=".mov", mime="video/quicktime",
               backend="ffmpeg", encoder="libx264", audio=True, even_dims=True, options=["fps", "crf", "preset", "audio"],
               description="H.264 в контейнере QuickTime."),
    FormatSpec(id="webm", label="WebM · VP9 (с альфой)", category="video", extension=".webm", mime="video/webm",
               backend="ffmpeg", encoder="libvpx-vp9", alpha=True, audio=True, even_dims=True, options=["fps", "crf", "audio"],
               description="Открытый формат для веба; умеет прозрачность."),
    FormatSpec(id="mkv_ffv1", label="MKV · FFV1 (без потерь)", category="video", extension=".mkv", mime="video/x-matroska",
               backend="ffmpeg", encoder="ffv1", alpha=True, audio=True, options=["fps", "audio"],
               description="Архивное видео без потерь, большой размер."),
    FormatSpec(id="png_seq", label="Последовательность PNG (ZIP)", category="sequence", extension=".zip",
               mime="application/zip", backend="zip", alpha=True, options=["fps"],
               description="Каждый кадр — отдельный PNG внутри ZIP-архива."),
]

_BY_ID = {f.id: f for f in _FORMATS}

_ENCODERS_LOCK = threading.Lock()


@lru_cache(maxsize=8)
def ffmpeg_encoders(ffmpeg_path: str | None) -> frozenset[str]:
    """Множество имён видеоэнкодеров ffmpeg (пусто, если ffmpeg недоступен)."""
    if not ffmpeg_path:
        return frozenset()
    try:
        proc = subprocess.run(
            [ffmpeg_path, "-hide_banner", "-encoders"],
            capture_output=True, text=True, timeout=20, check=False, creationflags=SUBPROCESS_FLAGS,
        )
    except Exception:
        return frozenset()
    names: set[str] = set()
    for line in (proc.stdout or "").splitlines():
        parts = line.split()
        # формат строки: " V....D libx264  libx264 H.264 ..." — флаги, затем имя
        if len(parts) >= 2 and len(parts[0]) == 6 and parts[0][0] in "VAS":
            names.add(parts[1])
    return frozenset(names)


def _pillow_supports(fmt_id: str) -> tuple[bool, str]:
    try:
        from PIL import features

        if fmt_id == "webp" and not features.check("webp"):
            return False, "Pillow собран без поддержки WebP"
    except Exception:
        pass
    return True, ""


def list_formats(ffmpeg_path: str | None = None) -> list[FormatSpec]:
    """Форматы с отметкой доступности (по реально установленному ffmpeg и Pillow)."""
    ffmpeg = ffmpeg_path if ffmpeg_path is not None else find_ffmpeg()
    encoders = ffmpeg_encoders(ffmpeg)
    out: list[FormatSpec] = []
    for spec in _FORMATS:
        s = spec.model_copy()
        if s.backend == "ffmpeg":
            if not ffmpeg:
                s.available, s.unavailable_reason = False, "FFmpeg не найден"
            elif s.encoder and s.encoder not in encoders:
                s.available, s.unavailable_reason = False, f"в вашем FFmpeg нет кодека {s.encoder}"
        elif s.backend == "pillow":
            s.available, s.unavailable_reason = _pillow_supports(s.id)
        out.append(s)
    return out


def get_format(fmt: ExportFormat | str, ffmpeg_path: str | None = None) -> FormatSpec:
    fid = fmt.value if isinstance(fmt, ExportFormat) else ExportFormat(fmt).value
    for s in list_formats(ffmpeg_path):
        if s.id == fid:
            return s
    return _BY_ID[fid]


def format_ids() -> list[str]:
    return [f.id for f in _FORMATS]
