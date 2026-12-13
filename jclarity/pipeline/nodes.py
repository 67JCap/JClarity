"""Описание узлов конвейера для документации, UI и ИИ-агентов."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from jclarity.compiler.models import CompileResult


@dataclass
class PipelineContext:
    """Контекст выполнения кадра в конвейере."""

    frame_index: int
    time_sec: float
    width: int
    height: int
    fps: float
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class CompiledShaderPass:
    """Скомпилированный через Slang проход шейдера с параметрами."""

    pass_id: str
    shader_name: str
    compile_result: CompileResult
    params: dict[str, Any] = field(default_factory=dict)
    enabled: bool = True


class NodeRegistry:
    """Реестр типов узлов конвейера (используется в /api/ai/capabilities)."""

    NODE_TYPES: dict[str, str] = {
        "media_source": "Источник: изображение, видео (тип определяется автоматически) или процедурная тест-карта",
        "shader_pass": "Шейдерный проход (Slang или GLSL → компиляция через slangc → WebGL2/OpenGL)",
        "media_export": "Экспорт: PNG/JPEG/WebP/TIFF/BMP, GIF/APNG/WebP-анимация, MP4/MOV/WebM/MKV, ZIP-последовательность",
    }

    @classmethod
    def describe(cls) -> dict[str, str]:
        return dict(cls.NODE_TYPES)
