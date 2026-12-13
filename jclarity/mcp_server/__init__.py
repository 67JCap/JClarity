"""MCP-сервер JClarity: ``python -m jclarity.mcp_server``."""

from jclarity.mcp_server.server import MCP_API, create_http_app, create_mcp_server

__all__ = ["MCP_API", "create_http_app", "create_mcp_server"]
