"""Наблюдатель за файлами (watchdog): шейдеры, пайплайны, статика интерфейса."""

from __future__ import annotations

import threading
from pathlib import Path

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from jclarity.hot_reload.manager import SHADER_SUFFIXES, HotReloadManager

_IGNORED_SUFFIXES = (".tmp", ".swp", ".swx", ".swo", "~", ".crdownload", ".part", ".bak")


def _ignored(path: Path) -> bool:
    n = path.name
    return n.startswith(".") or n.endswith(_IGNORED_SUFFIXES) or "__pycache__" in path.parts or n.startswith("~")


class _Debouncer:
    """Склеивает серию событий по одному файлу (редакторы пишут файл несколькими операциями)."""

    def __init__(self, delay: float = 0.15) -> None:
        self.delay = delay
        self._timers: dict[str, threading.Timer] = {}
        self._lock = threading.Lock()

    def call(self, key: str, fn, *args) -> None:
        with self._lock:
            old = self._timers.pop(key, None)
            if old:
                old.cancel()
            t = threading.Timer(self.delay, self._fire, args=(key, fn, args))
            t.daemon = True
            self._timers[key] = t
            t.start()

    def _fire(self, key: str, fn, args) -> None:
        with self._lock:
            self._timers.pop(key, None)
        try:
            fn(*args)
        except Exception:
            pass


class _Handler(FileSystemEventHandler):
    def __init__(self, manager: HotReloadManager, kind: str, root: Path, debouncer: _Debouncer) -> None:
        self.manager, self.kind, self.root, self.debouncer = manager, kind, root, debouncer

    # watchdog вызывает on_any_event для всех типов; moved нужен для «атомарной» записи (tmp → rename)
    def on_any_event(self, event: FileSystemEvent) -> None:
        if event.is_directory or event.event_type not in ("created", "modified", "moved", "deleted"):
            return
        paths = [Path(str(event.src_path))]
        dest = getattr(event, "dest_path", None)
        if event.event_type == "moved" and dest:
            paths = [Path(str(event.src_path)), Path(str(dest))]
        for p in paths:
            if _ignored(p):
                continue
            self.debouncer.call(f"{self.kind}:{p}", self._dispatch, p)

    def _dispatch(self, path: Path) -> None:
        if self.kind == "shaders":
            try:
                rel = path.resolve().relative_to(self.root.resolve())
            except ValueError:
                rel = Path(path.name)
            if len(rel.parts) > 1:  # shaders/lib/** — общая библиотека
                if rel.parts[0] == "lib":
                    self.manager.handle_library_change(path, self.root)
                return
            if path.suffix.lower() not in SHADER_SUFFIXES:
                return
            if path.exists():
                self.manager.handle_shader_change(path)
            else:
                self.manager.handle_shader_removed(path)
        elif self.kind == "pipelines":
            self.manager.handle_pipeline_change(path)
        elif self.kind == "static":
            if path.exists():
                self.manager.handle_ui_change(path)


class HotReloadWatcher:
    def __init__(self, manager: HotReloadManager, shaders_dir: Path, pipelines_dir: Path, static_dir: Path) -> None:
        self.manager = manager
        self.dirs = {"shaders": shaders_dir, "pipelines": pipelines_dir, "static": static_dir}
        self.observer = Observer()
        self._debouncer = _Debouncer()
        self._running = False

    def start(self) -> None:
        if self._running:
            return
        for kind, directory in self.dirs.items():
            directory.mkdir(parents=True, exist_ok=True)
            self.observer.schedule(_Handler(self.manager, kind, directory, self._debouncer), str(directory), recursive=True)
        self.observer.daemon = True
        self.observer.start()
        self._running = True

    def stop(self) -> None:
        if not self._running:
            return
        self.observer.stop()
        self.observer.join(timeout=3)
        self._running = False
