"""Типизированные модели результата компиляции шейдера."""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, computed_field

from jclarity.compiler.metadata import UniformParam


class ShaderLanguage(str, Enum):
    SLANG = "slang"
    GLSL = "glsl"


class ShaderDiagnostic(BaseModel):
    """Одно сообщение компилятора. ``line == 0`` — местоположение неизвестно."""

    severity: str = "error"  # error | warning | note
    line: int = 0
    column: int = 0
    end_line: int = 0
    end_column: int = 0
    code: str = ""
    message: str
    detail: str = ""
    source: str = "slang"  # slang | adapter | jclarity | webgl

    @computed_field  # type: ignore[prop-decorator]
    @property
    def full_message(self) -> str:
        """Сообщение для людей: «undefined identifier» + подпись → «undefined identifier 'nope'.»"""
        if not self.detail or self.detail == self.message:
            return self.message
        if self.detail.lower().startswith(self.message.lower()):
            return self.detail
        return f"{self.message}: {self.detail}"


class GlUniform(BaseModel):
    """Активный uniform итогового GLSL (после «разворачивания» блоков Slang)."""

    name: str
    gl_type: str  # float, vec2, int, bool, sampler2D, mat3, <struct>
    array_size: int | None = None
    is_sampler: bool = False


class CompileResult(BaseModel):
    success: bool
    language: ShaderLanguage
    entry_point: str
    # Полный фрагментный шейдер для WebGL2 (#version 300 es) — исполняется в браузере.
    webgl2_source: str = ""
    # Полный фрагментный шейдер для GL 3.30 core — исполняется на сервере (ModernGL).
    desktop_source: str = ""
    # Алиас desktop_source (обратная совместимость с версией 0.1).
    glsl_source: str = ""
    # «Сырой» вывод slangc (для отладки адаптера).
    raw_glsl: str = ""
    diagnostics: list[ShaderDiagnostic] = Field(default_factory=list)
    uniforms: list[UniformParam] = Field(default_factory=list)
    gl_uniforms: list[GlUniform] = Field(default_factory=list)
    reflection: dict[str, Any] | None = None
    compile_time_ms: float = 0.0
    slangc_version: str = ""
    cache_hit: bool = False
    source_hash: str = ""
    mode: str = ""  # slang | glsl | glsl-legacy | shadertoy
    notes: list[str] = Field(default_factory=list)

    @property
    def errors(self) -> list[ShaderDiagnostic]:
        return [d for d in self.diagnostics if d.severity == "error"]

    def error_summary(self, limit: int = 6) -> str:
        parts = []
        for d in self.errors[:limit]:
            loc = f"L{d.line}:{d.column} " if d.line else ""
            parts.append(f"{loc}{d.full_message}")
        extra = len(self.errors) - limit
        if extra > 0:
            parts.append(f"… и ещё {extra}")
        return "; ".join(parts)
