"""Поиск внешних инструментов: ``slangc``, ``ffmpeg``, ``ffprobe``.

Порядок поиска для каждого инструмента:
    1. явно заданный путь (jclarity.toml / переменная окружения),
    2. PATH,
    3. локальная папка ``.tools/`` (её создаёт install_windows.bat / install.sh),
    4. типичные каталоги установки (WinGet на Windows),
    5. для ffmpeg — бинарник из пакета ``imageio-ffmpeg`` (если установлен).

Благодаря этому после установки не нужно перезапускать терминал или править PATH.
"""

from __future__ import annotations

import glob
import os
import shutil
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

from jclarity.config import PROJECT_DIR, get_settings

IS_WINDOWS = os.name == "nt"
EXE = ".exe" if IS_WINDOWS else ""

# Чтобы на Windows не мигали консольные окна при запуске дочерних процессов.
SUBPROCESS_FLAGS: int = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WINDOWS else 0


def _is_executable_file(p: Path) -> bool:
    return p.is_file() and (IS_WINDOWS or os.access(p, os.X_OK))


def _resolve_explicit(path_or_name: str) -> str | None:
    """Принимает абсолютный/относительный путь или имя команды из PATH."""
    if not path_or_name:
        return None
    p = Path(path_or_name).expanduser()
    if p.is_file():
        return str(p.resolve())
    found = shutil.which(path_or_name)
    return found


def _glob_first(patterns: list[str]) -> str | None:
    for pattern in patterns:
        matches = sorted(glob.glob(pattern, recursive=True))
        for m in matches:
            if _is_executable_file(Path(m)):
                return str(Path(m).resolve())
    return None


def _roots() -> list[Path]:
    """Корни, где может лежать папка .tools: рабочий корень (JCLARITY_ROOT) и каталог самого проекта."""
    roots = [get_settings().root_dir, PROJECT_DIR]
    out: list[Path] = []
    for r in roots:
        if r not in out:
            out.append(r)
    return out


def _winget_dirs() -> list[str]:
    local = os.getenv("LOCALAPPDATA")
    if not IS_WINDOWS or not local:
        return []
    base = Path(local) / "Microsoft" / "WinGet"
    return [str(base / "Links"), str(base / "Packages")]


@lru_cache(maxsize=16)
def find_slangc(configured: str | None = None) -> str | None:
    """Возвращает абсолютный путь к ``slangc`` или ``None``."""
    settings = get_settings()
    configured = configured if configured is not None else settings.compiler.slangc_path
    if found := _resolve_explicit(configured):
        return found
    if found := _resolve_explicit("slangc"):
        return found
    patterns: list[str] = []
    for root in _roots():
        patterns += [
            str(root / ".tools" / "slang" / "bin" / f"slangc{EXE}"),
            str(root / ".tools" / "slang" / "**" / f"slangc{EXE}"),
            str(root / "tools" / "slang" / "**" / f"slangc{EXE}"),
        ]
    return _glob_first(patterns)


@lru_cache(maxsize=16)
def find_ffmpeg(configured: str | None = None) -> str | None:
    """Возвращает абсолютный путь к ``ffmpeg`` или ``None``."""
    settings = get_settings()
    configured = configured if configured is not None else settings.export.ffmpeg_path
    if found := _resolve_explicit(configured):
        return found
    if found := _resolve_explicit("ffmpeg"):
        return found
    patterns: list[str] = []
    for root in _roots():
        patterns += [
            str(root / ".tools" / "ffmpeg" / "bin" / f"ffmpeg{EXE}"),
            str(root / ".tools" / "ffmpeg" / "**" / f"ffmpeg{EXE}"),
        ]
    for wd in _winget_dirs():
        patterns.append(os.path.join(wd, f"ffmpeg{EXE}"))
        patterns.append(os.path.join(wd, "**", "bin", f"ffmpeg{EXE}"))
    if found := _glob_first(patterns):
        return found
    # Последний шанс: статическая сборка из imageio-ffmpeg.
    try:  # pragma: no cover - зависит от окружения
        import imageio_ffmpeg  # type: ignore[import-not-found]

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).is_file():
            return str(Path(exe).resolve())
    except Exception:
        pass
    return None


@lru_cache(maxsize=16)
def find_ffprobe(configured: str | None = None, ffmpeg: str | None = None) -> str | None:
    """Возвращает путь к ``ffprobe`` или ``None`` (тогда используется разбор вывода ffmpeg)."""
    settings = get_settings()
    configured = configured if configured is not None else settings.export.ffprobe_path
    if found := _resolve_explicit(configured):
        return found
    if found := _resolve_explicit("ffprobe"):
        return found
    ffmpeg = ffmpeg or find_ffmpeg()
    if ffmpeg:
        sibling = Path(ffmpeg).with_name(f"ffprobe{EXE}")
        if _is_executable_file(sibling):
            return str(sibling)
    patterns = [str(root / ".tools" / "ffmpeg" / "**" / f"ffprobe{EXE}") for root in _roots()]
    for wd in _winget_dirs():
        patterns.append(os.path.join(wd, f"ffprobe{EXE}"))
        patterns.append(os.path.join(wd, "**", "bin", f"ffprobe{EXE}"))
    return _glob_first(patterns)


def clear_tool_cache() -> None:
    find_slangc.cache_clear()
    find_ffmpeg.cache_clear()
    find_ffprobe.cache_clear()


def run_quiet(cmd: list[str], timeout: float = 30.0, input_bytes: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    """subprocess.run без консольного окна на Windows; stdout/stderr — как bytes."""
    return subprocess.run(
        cmd,
        input=input_bytes,
        capture_output=True,
        timeout=timeout,
        check=False,
        creationflags=SUBPROCESS_FLAGS,
    )


def python_executable() -> str:
    return sys.executable
