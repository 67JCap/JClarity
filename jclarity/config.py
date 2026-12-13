"""Конфигурация JClarity: jclarity.toml + переменные окружения.

Порядок приоритета (от высшего к низшему):
    1. переменные окружения (JCLARITY_*),
    2. jclarity.toml в корне проекта,
    3. значения по умолчанию.

``JCLARITY_ROOT`` позволяет вынести рабочие папки (shaders/, pipelines/, workspace/)
в другое место — это используется в тестах и при запуске MCP-сервера из чужого cwd.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover
    import tomli as tomllib  # type: ignore[no-redef]


PACKAGE_DIR = Path(__file__).resolve().parent
PROJECT_DIR = PACKAGE_DIR.parent


class ServerConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8420
    hot_reload: bool = True


class CompilerConfig(BaseModel):
    # "slangc" = искать в PATH, затем в .tools/slang (его ставит install_windows.bat)
    slangc_path: str = "slangc"
    entry_point: str = "fragmentMain"
    timeout_sec: float = 30.0
    cache: bool = True


class PathsConfig(BaseModel):
    shaders_dir: str = "shaders"
    pipelines_dir: str = "pipelines"
    uploads_dir: str = "workspace/uploads"
    outputs_dir: str = "workspace/outputs"
    cache_dir: str = "workspace/cache"


class ExportConfig(BaseModel):
    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"
    default_fps: int = 30
    mp4_crf: int = 18
    max_upload_mb: int = 8192
    preview_max_dimension: int = 2560


class McpConfig(BaseModel):
    enabled: bool = True
    mount_path: str = "/mcp"
    # Разрешить агентам менять/удалять файлы шейдеров и пайплайнов.
    allow_write: bool = True


class Settings(BaseModel):
    root_dir: Path = Field(default_factory=lambda: PROJECT_DIR)
    server: ServerConfig = Field(default_factory=ServerConfig)
    compiler: CompilerConfig = Field(default_factory=CompilerConfig)
    paths: PathsConfig = Field(default_factory=PathsConfig)
    export: ExportConfig = Field(default_factory=ExportConfig)
    mcp: McpConfig = Field(default_factory=McpConfig)

    def resolve_path(self, rel_or_abs: str | Path) -> Path:
        p = Path(rel_or_abs)
        return p if p.is_absolute() else (self.root_dir / p)

    # Удобные геттеры рабочих директорий -------------------------------------------------
    @property
    def shaders_dir(self) -> Path:
        return self.resolve_path(self.paths.shaders_dir)

    @property
    def pipelines_dir(self) -> Path:
        return self.resolve_path(self.paths.pipelines_dir)

    @property
    def uploads_dir(self) -> Path:
        return self.resolve_path(self.paths.uploads_dir)

    @property
    def outputs_dir(self) -> Path:
        return self.resolve_path(self.paths.outputs_dir)

    @property
    def cache_dir(self) -> Path:
        return self.resolve_path(self.paths.cache_dir)

    @property
    def static_dir(self) -> Path:
        return PACKAGE_DIR / "web" / "static"

    def ensure_dirs(self) -> None:
        for d in (self.shaders_dir, self.pipelines_dir, self.uploads_dir, self.outputs_dir, self.cache_dir):
            d.mkdir(parents=True, exist_ok=True)


def _truthy(value: str) -> bool:
    return value.strip().lower() not in ("0", "false", "no", "off", "")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    root_dir = Path(os.getenv("JCLARITY_ROOT") or PROJECT_DIR).resolve()

    data: dict[str, Any] = {}
    # jclarity.toml ищем сначала в выбранном корне, затем рядом с пакетом.
    for toml_path in (root_dir / "jclarity.toml", PROJECT_DIR / "jclarity.toml"):
        if toml_path.is_file():
            with toml_path.open("rb") as f:
                data = tomllib.load(f)
            break

    data.pop("root_dir", None)
    settings = Settings(root_dir=root_dir, **data)

    # Переопределения из окружения -------------------------------------------------------
    if v := os.getenv("JCLARITY_SLANGC_PATH"):
        settings.compiler.slangc_path = v
    if v := os.getenv("JCLARITY_FFMPEG_PATH"):
        settings.export.ffmpeg_path = v
    if v := os.getenv("JCLARITY_FFPROBE_PATH"):
        settings.export.ffprobe_path = v
    if v := os.getenv("JCLARITY_HOST"):
        settings.server.host = v
    if v := os.getenv("JCLARITY_PORT"):
        settings.server.port = int(v)
    if v := os.getenv("JCLARITY_HOT_RELOAD"):
        settings.server.hot_reload = _truthy(v)
    return settings


def reset_settings_cache() -> None:
    """Сбрасывает кэш настроек (нужно тестам, которые меняют окружение)."""
    get_settings.cache_clear()
