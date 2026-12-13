"""AIOrchestrator: программный фасад для ИИ-агентов, управляющих конвейером JClarity.

Для внешних агентов предпочтителен MCP-сервер (``python -m jclarity.mcp_server``); этот класс —
удобная Python-обёртка над теми же сервисами.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from jclarity.compiler import CompileResult, ShaderLanguage
from jclarity.media.formats import list_formats
from jclarity.pipeline.models import PipelineResult, PipelineSpec
from jclarity.pipeline.nodes import NodeRegistry
from jclarity.services import get_services
from jclarity.tools_locator import find_ffmpeg


class CapabilitiesReport(BaseModel):
    project: str = "JClarity"
    slangc_available: bool
    slangc_version: str
    ffmpeg_available: bool
    hot_reload_enabled: bool
    supported_export_formats: list[str] = Field(default_factory=list)
    unavailable_export_formats: dict[str, str] = Field(default_factory=dict)
    node_types: dict[str, str] = Field(default_factory=dict)
    available_shaders: list[str] = Field(default_factory=list)


class AIOrchestrator:
    """Единая точка входа для ИИ-агентов (инспекция, валидация, запуск конвейера)."""

    def __init__(self) -> None:
        self.services = get_services()
        self.settings = self.services.settings
        self.compiler = self.services.compiler
        self.engine = self.services.engine

    def inspect_capabilities(self) -> CapabilitiesReport:
        slang_ok, slang_ver = self.compiler.is_available()
        formats = list_formats()
        return CapabilitiesReport(
            slangc_available=slang_ok,
            slangc_version=slang_ver,
            ffmpeg_available=find_ffmpeg() is not None,
            hot_reload_enabled=self.settings.server.hot_reload,
            supported_export_formats=[f.id for f in formats if f.available],
            unavailable_export_formats={f.id: f.unavailable_reason for f in formats if not f.available},
            node_types=NodeRegistry.describe(),
            available_shaders=self.engine.list_available_shaders(),
        )

    def compile_and_diagnose(
        self, source: str, language: ShaderLanguage = ShaderLanguage.SLANG, entry_point: str | None = None
    ) -> CompileResult:
        return self.compiler.compile(source=source, language=language, entry_point=entry_point)

    def validate_pipeline(self, spec: PipelineSpec) -> dict[str, Any]:
        """Компилирует все проходы, проверяет вход и формат — без запуска рендера."""
        report = self.engine.validate(spec)
        report["compiled_passes"] = sum(1 for p in spec.passes if p.enabled)
        return report

    def execute_pipeline(self, spec: PipelineSpec) -> PipelineResult:
        return self.engine.execute(spec)

    def save_shader(self, shader_name: str, source: str) -> Path:
        """Сохраняет шейдер (атомарно) и уведомляет открытые превью."""
        from jclarity.ai.toolkit import _atomic_write, _shader_filename

        language = "glsl" if Path(shader_name).suffix.lower() in (".glsl", ".frag", ".fs") else "slang"
        name = _shader_filename(shader_name, language)
        path = self.engine.shader_path(name)
        _atomic_write(path, source)
        self.services.hub.notify_shader(name, source, force=True, origin="api")
        return path
