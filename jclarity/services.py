"""Общие сервисы процесса: компилятор, движок, очередь заданий, хранилище, хаб горячей перезагрузки.

Один набор синглтонов используют и веб-приложение, и MCP-сервер (в том числе когда MCP смонтирован
внутрь веб-процесса) — поэтому правка шейдера агентом мгновенно появляется в открытом браузере.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

from jclarity.compiler import SlangCompiler
from jclarity.config import Settings, get_settings
from jclarity.hot_reload.manager import HotReloadManager
from jclarity.pipeline.engine import PipelineEngine
from jclarity.pipeline.jobs import JobInfo, JobManager
from jclarity.pipeline.store import PipelineStore


@dataclass
class Services:
    settings: Settings
    compiler: SlangCompiler
    engine: PipelineEngine
    jobs: JobManager
    store: PipelineStore
    hub: HotReloadManager


_services: Services | None = None
_lock = threading.Lock()


def _build() -> Services:
    settings = get_settings()
    settings.ensure_dirs()
    compiler = SlangCompiler()
    engine = PipelineEngine(compiler=compiler, settings=settings)
    hub = HotReloadManager(compiler=compiler, hot_reload_enabled=settings.server.hot_reload)
    hub.prime(settings.shaders_dir)

    def on_job_update(job: JobInfo) -> None:
        hub.publish({"event": "job_update", "job": job.model_dump(mode="json")})

    jobs = JobManager(engine, on_update=on_job_update)
    return Services(settings=settings, compiler=compiler, engine=engine, jobs=jobs, store=PipelineStore(settings), hub=hub)


def get_services() -> Services:
    global _services
    if _services is None:
        with _lock:
            if _services is None:
                _services = _build()
    return _services


def reset_services() -> None:
    """Для тестов: пересоздать сервисы (например, после смены JCLARITY_ROOT)."""
    global _services
    with _lock:
        if _services is not None:
            try:
                _services.jobs.shutdown()
            except Exception:
                pass
        _services = None
