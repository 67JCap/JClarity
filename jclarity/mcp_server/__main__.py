"""Запуск MCP-сервера JClarity.

Примеры::

    python -m jclarity.mcp_server                       # stdio (для Claude Desktop, Cursor, Cline …)
    python -m jclarity.mcp_server --transport http      # Streamable HTTP на http://127.0.0.1:8421/mcp
    python -m jclarity.mcp_server --print-config        # готовый фрагмент конфигурации для клиента

В режиме stdio **ничего, кроме протокола, не печатается в stdout** — вся диагностика идёт в stderr.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _client_config(python: str, root: Path) -> dict:
    return {
        "mcpServers": {
            "jclarity": {
                "command": python,
                "args": ["-m", "jclarity.mcp_server"],
                "cwd": str(root),
                "env": {"JCLARITY_ROOT": str(root)},
            }
        }
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jclarity-mcp", description="MCP-сервер JClarity")
    parser.add_argument("--transport", choices=["stdio", "http", "streamable-http", "sse"], default="stdio")
    parser.add_argument("--host", default="127.0.0.1", help="Адрес для HTTP-транспорта (по умолчанию только localhost).")
    parser.add_argument("--port", type=int, default=8421, help="Порт для HTTP-транспорта.")
    parser.add_argument("--print-config", action="store_true", help="Напечатать конфигурацию для MCP-клиента и выйти.")
    args = parser.parse_args(argv)

    from jclarity.config import get_settings

    settings = get_settings()
    if args.print_config:
        print(json.dumps(_client_config(sys.executable, settings.root_dir), ensure_ascii=True, indent=2))
        return 0

    from jclarity.mcp_server.server import create_http_app, create_mcp_server
    from jclarity.services import get_services

    get_services()  # создаёт рабочие каталоги и сервисы
    server = create_mcp_server()

    if args.transport == "stdio":
        server.run("stdio")
        return 0
    if args.transport == "sse":
        server.run("sse")
        return 0

    import uvicorn

    app = create_http_app(server, path="/mcp", host=args.host)
    print(f"JClarity MCP: http://{args.host}:{args.port}/mcp", file=sys.stderr)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
