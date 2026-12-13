"""Запуск JClarity (консольная команда ``jclarity`` и ``python run.py``).

    python run.py                 # http://127.0.0.1:8420, hot reload включён
    python run.py --no-reload     # без перезапуска при правке Python-кода
    python run.py --open          # открыть браузер
    python run.py --port 9000
    python run.py --check         # только диагностика окружения (Slang, FFmpeg, GPU)

Hot reload трёх уровней:
  • шейдеры (shaders/**) и пайплайны — подхватываются на лету, без перезапуска;
  • интерфейс (web/static/**) — CSS подменяется на лету, остальное перезагружает страницу;
  • Python-код (jclarity/**.py) — uvicorn перезапускает сервер, страница обновляется сама.
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
import time
import webbrowser

import uvicorn

from jclarity import __version__
from jclarity.config import PACKAGE_DIR, get_settings


def _preflight() -> None:
    """Короткий отчёт об окружении с подсказками, что делать, если чего-то не хватает."""
    from jclarity.compiler import SlangCompiler
    from jclarity.media.formats import list_formats
    from jclarity.tools_locator import find_ffmpeg

    ok, ver = SlangCompiler().is_available()
    ffmpeg = find_ffmpeg()
    formats = list_formats()
    print(f"JClarity {__version__}")
    print(f"  Slang  : {'OK  ' + ver if ok else 'НЕ НАЙДЕН — запустите install_windows.bat (или install.sh)'}")
    print(f"  FFmpeg : {'OK  ' + ffmpeg if ffmpeg else 'не найден — видео и анимация недоступны (winget install Gyan.FFmpeg)'}")
    print(f"  Форматы: {sum(f.available for f in formats)}/{len(formats)} доступно")
    try:
        from jclarity.media.gpu_renderer import create_gl_context

        ctx = create_gl_context()
        print(f"  GPU    : OK  {ctx.info.get('GL_RENDERER')}")
        ctx.release()
    except Exception as exc:  # noqa: BLE001
        print(f"  GPU    : серверный рендер недоступен ({str(exc).splitlines()[0]}); предпросмотр в браузере работает")


def _safe_streams() -> None:
    """Консоли Windows с устаревшей кодовой страницей не должны ронять запуск из-за кириллицы в сообщениях."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")  # type: ignore[union-attr]
        except Exception:
            pass


def main(argv: list[str] | None = None) -> int:
    _safe_streams()
    settings = get_settings()
    parser = argparse.ArgumentParser(prog="jclarity", description="JClarity — Slang shader studio")
    parser.add_argument("--host", default=settings.server.host)
    parser.add_argument("--port", type=int, default=settings.server.port)
    parser.add_argument("--no-reload", action="store_true", help="не перезапускать сервер при изменении Python-кода")
    parser.add_argument("--open", action="store_true", help="открыть браузер после запуска")
    parser.add_argument("--check", action="store_true", help="проверить окружение и выйти (код 1, если нет Slang)")
    args = parser.parse_args(argv)

    if args.check:
        _preflight()
        from jclarity.compiler import SlangCompiler

        return 0 if SlangCompiler().is_available()[0] else 1

    reload = settings.server.hot_reload and not args.no_reload
    os.environ["JCLARITY_HOT_RELOAD"] = "1" if reload else "0"
    settings.ensure_dirs()
    # Диагностику и открытие браузера выполняет только «родительский» процесс (не дочерний после reload).
    if os.environ.get("JCLARITY_CHILD") != "1":
        _preflight()
        os.environ["JCLARITY_CHILD"] = "1"
        url = f"http://{'localhost' if args.host in ('0.0.0.0', '127.0.0.1') else args.host}:{args.port}/"
        print(f"  Адрес  : {url}   (Ctrl+C — остановить)")
        print(f"  MCP    : {url}mcp   |   stdio: python -m jclarity.mcp_server")
        if args.open:
            threading.Thread(target=lambda: (time.sleep(1.8), webbrowser.open(url)), daemon=True).start()

    uvicorn.run(
        "jclarity.web.app:app",
        host=args.host,
        port=args.port,
        reload=reload,
        reload_dirs=[str(PACKAGE_DIR)] if reload else None,
        reload_includes=["*.py"] if reload else None,
        log_level="warning",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
