"""JSON-схемы инструментов для ИИ (OpenAI function calling / MCP-совместимые).

Схемы генерируются из реестра ``jclarity.ai.toolkit`` — они всегда совпадают с реальными функциями
и с инструментами MCP-сервера.
"""

from __future__ import annotations

from typing import Any

from jclarity.ai.toolkit import openai_schema


def get_ai_tools_schema() -> list[dict[str, Any]]:
    """Декларация инструментов JClarity для LLM-агентов (имена с префиксом ``jclarity_``)."""
    return openai_schema()
