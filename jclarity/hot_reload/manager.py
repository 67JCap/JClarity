"""Менеджер Hot Reload: WebSocket-рассылка обновлений шейдеров, пайплайнов и интерфейса.

Уровни «горячей» перезагрузки в JClarity:

1. **Шейдеры** (``shaders/*.slang|glsl``, ``shaders/lib/**``) — перекомпиляция через Slang и мгновенная
   подмена программы в открытых превью без перезагрузки страницы.
2. **Интерфейс** (``web/static/**``) — CSS подменяется на лету, остальное перезагружает страницу.
3. **Python-код** — uvicorn перезапускает процесс; клиенты переподключаются и по смене ``boot_id``
   сами перезагружают страницу.
"""

from __future__ import annotations

import asyncio
import hashlib
import threading
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any

from fastapi import WebSocket

from jclarity import __version__
from jclarity.compiler import SlangCompiler, language_for_name

SHADER_SUFFIXES = (".slang", ".glsl")


class HotReloadManager:
    """Хранит WebSocket-подключения и публикует события (потокобезопасно)."""

    def __init__(self, compiler: SlangCompiler | None = None, hot_reload_enabled: bool = True) -> None:
        self.clients: set[WebSocket] = set()
        self.compiler = compiler or SlangCompiler()
        self.enabled = hot_reload_enabled
        self.boot_id = uuid.uuid4().hex
        self.reload_count = 0
        self.history: deque[dict[str, Any]] = deque(maxlen=50)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._hashes: dict[str, str] = {}
        self._lock = threading.Lock()

    # --------------------------------------------------------------------- соединения --
    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self.clients.add(ws)
        await ws.send_json(
            {
                "event": "connected",
                "boot_id": self.boot_id,
                "hot_reload": self.enabled,
                "reload_count": self.reload_count,
                "version": __version__,
            }
        )

    def disconnect(self, ws: WebSocket) -> None:
        self.clients.discard(ws)

    async def broadcast(self, payload: dict[str, Any]) -> None:
        dead: list[WebSocket] = []
        for ws in list(self.clients):
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)

    def publish(self, payload: dict[str, Any]) -> None:
        """Отправка из любого потока."""
        payload = {**payload, "ts": time.time()}
        with self._lock:
            self.history.append({k: v for k, v in payload.items() if k not in ("compile_result", "source")})
        if self._loop and self._loop.is_running():
            asyncio.run_coroutine_threadsafe(self.broadcast(payload), self._loop)

    broadcast_threadsafe = publish  # совместимость с версией 0.1

    # ------------------------------------------------------------------------ шейдеры --
    def prime(self, shaders_dir: Path) -> None:
        """Запоминает хэши существующих шейдеров, чтобы повторная запись того же текста не вызывала событий."""
        if not shaders_dir.is_dir():
            return
        for p in shaders_dir.iterdir():
            if p.is_file() and p.suffix.lower() in SHADER_SUFFIXES and not p.name.startswith("."):
                try:
                    self._hashes[p.name] = self._digest(p.read_text(encoding="utf-8"))
                except (OSError, UnicodeDecodeError):
                    continue

    @staticmethod
    def _digest(text: str) -> str:
        return hashlib.sha1(text.encode("utf-8", errors="replace")).hexdigest()

    def notify_shader(self, name: str, source: str, *, force: bool = False, origin: str = "disk") -> bool:
        """Компилирует и публикует ``shader_updated``. Возвращает False, если содержимое не менялось."""
        digest = self._digest(source)
        with self._lock:
            if not force and self._hashes.get(name) == digest:
                return False
            self._hashes[name] = digest
        result = self.compiler.compile(source=source, language=language_for_name(name), filename_hint=Path(name).stem)
        self.reload_count += 1
        self.publish(
            {
                "event": "shader_updated",
                "shader_name": name,
                "reload_count": self.reload_count,
                "origin": origin,
                "success": result.success,
                "compile_result": result.model_dump(),
                "source": source,
            }
        )
        return True

    def handle_shader_change(self, path: Path) -> None:
        if path.suffix.lower() not in SHADER_SUFFIXES or not path.is_file():
            return
        try:
            source = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            time.sleep(0.1)  # файл мог быть ещё занят редактором
            try:
                source = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                return
        self.notify_shader(path.name, source)

    def handle_shader_removed(self, path: Path) -> None:
        if path.suffix.lower() not in SHADER_SUFFIXES or path.exists():
            return
        with self._lock:
            self._hashes.pop(path.name, None)
        self.reload_count += 1
        self.publish({"event": "shader_removed", "shader_name": path.name, "reload_count": self.reload_count})

    def handle_library_change(self, path: Path, shaders_dir: Path) -> None:
        """Изменился общий файл (shaders/lib/**): все шейдеры нужно перекомпилировать."""
        names: list[str] = []
        for p in sorted(shaders_dir.iterdir()):
            if p.is_file() and p.suffix.lower() in SHADER_SUFFIXES and not p.name.startswith("."):
                try:
                    self.notify_shader(p.name, p.read_text(encoding="utf-8"), force=True, origin="library")
                    names.append(p.name)
                except OSError:
                    continue
        self.publish({"event": "library_updated", "file": path.name, "shaders": names, "reload_count": self.reload_count})

    # -------------------------------------------------------------- пайплайны и интерфейс --
    def handle_pipeline_change(self, path: Path) -> None:
        if path.suffix.lower() != ".json":
            return
        self.reload_count += 1
        self.publish(
            {"event": "pipeline_updated" if path.exists() else "pipeline_removed", "pipeline_name": path.stem, "reload_count": self.reload_count}
        )

    def handle_ui_change(self, path: Path) -> None:
        self.reload_count += 1
        event = "css_updated" if path.suffix.lower() == ".css" else "ui_updated"
        self.publish({"event": event, "file": path.name, "reload_count": self.reload_count})

    # --------------------------------------------------------------------------- статус --
    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "boot_id": self.boot_id,
            "reload_count": self.reload_count,
            "clients": len(self.clients),
            "recent": list(self.history)[-15:],
        }
