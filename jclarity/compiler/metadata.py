"""Парсер аннотаций ``@param`` — источник подсказок для UI (слайдеры, цвета, чекбоксы) и схем ИИ.

Пример::

    // @param u_intensity float default=0.8 min=0.0 max=2.0 step=0.05 label="Интенсивность"
    // @param u_tint color default=[1.0,0.8,0.6] label="Оттенок"
    // @param u_invert bool default=false
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel


class UniformParam(BaseModel):
    name: str
    type: str = "float"  # float | int | bool | vec2 | vec3 | vec4 | color
    default: float | int | bool | list[float] = 0.0
    min_val: float | None = None
    max_val: float | None = None
    step: float | None = None
    label: str = ""
    description: str = ""
    # Реальный GLSL-тип (заполняется после компиляции): float, vec3, int, bool …
    gl_type: str = ""
    # False — аннотация есть, а uniform с таким именем в шейдере не найден.
    declared: bool = True


_PARAM_LINE_RE = re.compile(
    r"^\s*///?\s*@param\s+(?P<name>[A-Za-z_]\w*)\s+(?P<ptype>[A-Za-z0-9_]+)(?P<rest>.*)$"
)
_KV_RE = re.compile(r'(\w+)=(?:"([^"]*)"|\[([^\]]*)\]|([^\s]+))')

_VALID_TYPES = {"float", "int", "bool", "vec2", "vec3", "vec4", "color", "color3", "color4"}
_ALIASES = {
    "float2": "vec2",
    "float3": "vec3",
    "float4": "vec4",
    "uint": "int",
    "double": "float",
    "colour": "color",
    "rgb": "color",
    "rgba": "color",
}


def _parse_list(raw: str) -> list[float]:
    return [float(x.strip()) for x in raw.split(",") if x.strip()]


def _parse_scalar(raw: str, ptype: str) -> float | int | bool:
    raw = raw.strip()
    if ptype == "bool":
        return raw.lower() in ("true", "1", "yes", "on")
    if ptype == "int":
        return int(float(raw))
    return float(raw)


def components_of(ptype: str) -> int:
    return {"vec2": 2, "vec3": 3, "color3": 3, "color": 3, "vec4": 4, "color4": 4}.get(ptype, 1)


def default_for_type(ptype: str) -> float | int | bool | list[float]:
    if ptype == "bool":
        return False
    if ptype == "int":
        return 0
    if ptype in ("vec2",):
        return [0.0, 0.0]
    if ptype in ("vec3", "color", "color3"):
        return [1.0, 1.0, 1.0]
    if ptype in ("vec4", "color4"):
        return [1.0, 1.0, 1.0, 1.0]
    return 0.0


def parse_param_annotations(source: str) -> list[UniformParam]:
    """Извлекает ``@param`` из исходника ``.slang`` / ``.glsl`` (порядок сохраняется)."""
    params: list[UniformParam] = []
    seen: set[str] = set()
    for line in source.splitlines():
        m = _PARAM_LINE_RE.match(line)
        if not m:
            continue
        name = m.group("name")
        if name in seen:
            continue
        ptype = m.group("ptype").lower()
        ptype = _ALIASES.get(ptype, ptype)
        if ptype not in _VALID_TYPES:
            ptype = "float"
        rest = m.group("rest") or ""

        attrs: dict[str, Any] = {}
        for km in _KV_RE.finditer(rest):
            key = km.group(1).lower()
            if km.group(2) is not None:
                attrs[key] = km.group(2)
            elif km.group(3) is not None:
                attrs[key] = _parse_list(km.group(3))
            else:
                attrs[key] = km.group(4)

        default: Any = default_for_type(ptype)
        try:
            if "default" in attrs:
                raw_def = attrs["default"]
                default = raw_def if isinstance(raw_def, list) else _parse_scalar(str(raw_def), ptype)
                n = components_of(ptype)
                if n > 1 and not isinstance(default, list):
                    default = [float(default)] * n
                if n > 1 and isinstance(default, list) and len(default) < n:
                    default = default + [1.0] * (n - len(default))
        except (ValueError, TypeError):
            default = default_for_type(ptype)

        def _f(key: str) -> float | None:
            try:
                return float(attrs[key]) if key in attrs and not isinstance(attrs[key], list) else None
            except ValueError:
                return None

        seen.add(name)
        params.append(
            UniformParam(
                name=name,
                type="color" if ptype in ("color3", "color4") else ptype,
                default=default,
                min_val=_f("min"),
                max_val=_f("max"),
                step=_f("step"),
                label=str(attrs.get("label", name)),
                description=str(attrs.get("desc", attrs.get("description", ""))),
            )
        )
    return params
