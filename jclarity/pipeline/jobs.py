"""Очередь заданий: экспорт выполняется в фоне, UI получает прогресс, задание можно отменить.

* ``_gpu_pool`` — один рабочий поток для тяжёлых экспортов (последовательно, без борьбы за GPU/CPU);
* ``_preview_pool`` — отдельный поток для быстрых превью, чтобы они не ждали длинный экспорт.
"""

from __future__ import annotations

import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from enum import Enum
from typing import Any, TypeVar

from pydantic import BaseModel

from jclarity.pipeline.engine import PipelineEngine
from jclarity.pipeline.models import PipelineResult, PipelineSpec


def _plural_ru(n: int, one: str, few: str, many: str) -> str:
    """Склонение существительного после числа: 1 файл, 2 файла, 5 файлов, 21 файл, 12 файлов."""
    n = abs(int(n))
    if 11 <= n % 100 <= 14:
        return many
    return one if n % 10 == 1 else few if 2 <= n % 10 <= 4 else many

T = TypeVar("T")


class JobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    ERROR = "error"
    CANCELLED = "cancelled"


class JobInfo(BaseModel):
    id: str
    name: str
    status: JobStatus = JobStatus.QUEUED
    progress: float = 0.0
    frames_done: int = 0
    frames_total: int = 0
    message: str = ""
    created_at: float
    started_at: float | None = None
    finished_at: float | None = None
    eta_sec: float | None = None
    speed_fps: float | None = None
    format: str = ""
    clips_total: int = 0          # при раздельном экспорте: сколько клипов в очереди
    clip_index: int | None = None  # номер обрабатываемого клипа (с нуля)
    clip_name: str = ""
    result: PipelineResult | None = None

    @property
    def finished(self) -> bool:
        return self.status in (JobStatus.DONE, JobStatus.ERROR, JobStatus.CANCELLED)


class JobManager:
    def __init__(
        self,
        engine: PipelineEngine,
        on_update: Callable[[JobInfo], None] | None = None,
        max_history: int = 100,
    ) -> None:
        self.engine = engine
        self.on_update = on_update
        self.max_history = max_history
        self._jobs: OrderedDict[str, JobInfo] = OrderedDict()
        self._cancel: dict[str, threading.Event] = {}
        self._done: dict[str, threading.Event] = {}
        self._lock = threading.Lock()
        # Пулы создаются лениво и пересоздаются после shutdown(): lifespan приложения может запускаться повторно
        # в одном процессе (тесты, встраивание), а JobManager — общий синглтон.
        self._pools: dict[str, ThreadPoolExecutor] = {}
        self._last_emit: dict[str, float] = {}

    def _pool(self, kind: str) -> ThreadPoolExecutor:
        with self._lock:
            pool = self._pools.get(kind)
            if pool is None:
                pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"jclarity-{kind}")
                self._pools[kind] = pool
            return pool

    # ------------------------------------------------------------------ служебное --
    def _emit(self, job: JobInfo, force: bool = False) -> None:
        if not self.on_update:
            return
        now = time.monotonic()
        if not force and now - self._last_emit.get(job.id, 0.0) < 0.12:
            return
        self._last_emit[job.id] = now
        try:
            self.on_update(job.model_copy(deep=True))
        except Exception:
            pass

    def _trim(self) -> None:
        while len(self._jobs) > self.max_history:
            oldest_id, oldest = next(iter(self._jobs.items()))
            if not oldest.finished:
                break
            self._jobs.popitem(last=False)
            self._cancel.pop(oldest_id, None)
            self._done.pop(oldest_id, None)
            self._last_emit.pop(oldest_id, None)

    # ------------------------------------------------------------------------- API --
    def submit(self, spec: PipelineSpec) -> JobInfo:
        job = JobInfo(id=uuid.uuid4().hex[:12], name=spec.name or "pipeline", created_at=time.time(), format=spec.export.format.value)
        cancel, done = threading.Event(), threading.Event()
        with self._lock:
            self._jobs[job.id] = job
            self._cancel[job.id] = cancel
            self._done[job.id] = done
            self._trim()
        self._emit(job, force=True)
        self._pool("render").submit(self._run, job.id, spec.model_copy(deep=True), cancel, done)
        return job.model_copy(deep=True)

    def _run(self, job_id: str, spec: PipelineSpec, cancel: threading.Event, done: threading.Event) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None:
            done.set()
            return
        if cancel.is_set():
            self._finish(job, PipelineResult(success=False, cancelled=True, errors=["Обработка отменена."]))
            done.set()
            return
        job.status = JobStatus.RUNNING
        job.started_at = time.time()
        job.message = "Запуск…"
        self._emit(job, force=True)

        def progress(frames_done: int, total: int, message: str) -> None:
            job.frames_done, job.frames_total, job.message = frames_done, total, message
            job.progress = (frames_done / total) if total else 0.0
            elapsed = time.time() - (job.started_at or time.time())
            if frames_done > 0 and elapsed > 0.2:
                job.speed_fps = round(frames_done / elapsed, 2)
                if total and job.speed_fps:
                    job.eta_sec = round(max(0.0, (total - frames_done) / job.speed_fps), 1)
            self._emit(job)

        def on_clip(index: int, total: int, name: str) -> None:
            job.clip_index, job.clips_total, job.clip_name = index, total, name
            self._emit(job, force=True)

        try:
            result = self.engine.execute(spec, progress=progress, cancel=cancel, on_clip=on_clip)
        except Exception as exc:  # непредвиденная ошибка не должна «убить» рабочий поток
            result = PipelineResult(success=False, errors=[f"Внутренняя ошибка: {type(exc).__name__}: {exc}"])
        self._finish(job, result)
        done.set()

    def _finish(self, job: JobInfo, result: PipelineResult) -> None:
        job.result = result
        job.finished_at = time.time()
        job.eta_sec = 0.0
        if result.cancelled:
            job.status, job.message = JobStatus.CANCELLED, "Отменено"
            if result.files:
                job.message += f" (готовые файлы сохранены: {len(result.files)})"
        elif result.success:
            job.status, job.progress, job.message = JobStatus.DONE, 1.0, "Готово"
            job.frames_done = job.frames_total = result.frames_processed
            if len(result.files) > 1:
                job.message = f"Готово: {len(result.files)} {_plural_ru(len(result.files), 'файл', 'файла', 'файлов')}"
        else:
            job.status, job.message = JobStatus.ERROR, (result.errors[0] if result.errors else "Ошибка")
            if result.files:
                job.message = f"Обработано {len(result.files)} из {len(result.clips) or len(result.files)} клипов. {job.message}"
        self._emit(job, force=True)

    def get(self, job_id: str) -> JobInfo | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return job.model_copy(deep=True) if job else None

    def list(self) -> list[JobInfo]:
        with self._lock:
            return [j.model_copy(deep=True) for j in reversed(self._jobs.values())]

    def cancel(self, job_id: str) -> bool:
        with self._lock:
            ev = self._cancel.get(job_id)
            job = self._jobs.get(job_id)
        if ev is None or job is None or job.finished:
            return False
        ev.set()
        return True

    def wait(self, job_id: str, timeout: float | None = None) -> JobInfo | None:
        with self._lock:
            ev = self._done.get(job_id)
        if ev is None:
            return self.get(job_id)
        ev.wait(timeout)
        return self.get(job_id)

    def run_preview(self, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        """Выполняет быструю задачу (превью) в отдельном потоке и ждёт результат."""
        fut: Future[T] = self._pool("preview").submit(fn, *args, **kwargs)
        return fut.result()

    def shutdown(self) -> None:
        for ev in list(self._cancel.values()):
            ev.set()
        with self._lock:
            pools = list(self._pools.values())
            self._pools.clear()
        for pool in pools:
            pool.shutdown(wait=False, cancel_futures=True)
