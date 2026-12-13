"""Склейка ``@param`` аннотаций с реально найденными uniform-ами итогового GLSL."""

from __future__ import annotations

from jclarity.compiler.metadata import UniformParam, components_of, default_for_type
from jclarity.compiler.models import GlUniform, ShaderDiagnostic

# Встроенные uniform-ы: их выставляет сам JClarity, в UI они не показываются.
BUILTIN_UNIFORMS: dict[str, str] = {
    "u_time": "float",
    "u_frame": "int",
    "u_resolution": "vec2",
    "u_mouse": "vec4",
    "u_input_tex": "sampler2D",
    "u_source_tex": "sampler2D",
}

_GL_TO_UI = {
    "float": "float",
    "int": "int",
    "uint": "int",
    "bool": "bool",
    "vec2": "vec2",
    "vec3": "vec3",
    "vec4": "vec4",
}


def build_ui_params(
    annotations: list[UniformParam],
    gl_uniforms: list[GlUniform],
) -> tuple[list[UniformParam], list[ShaderDiagnostic]]:
    """Возвращает список параметров для UI и предупреждения о расхождениях.

    * параметры из ``@param`` идут первыми и в заданном порядке;
    * uniform-ы без аннотации добавляются автоматически (диапазон 0..1);
    * встроенные uniform-ы (``u_time`` …) и сэмплеры пропускаются.
    """
    warnings: list[ShaderDiagnostic] = []
    by_gl = {u.name: u for u in gl_uniforms}
    result: list[UniformParam] = []
    used: set[str] = set()

    for ann in annotations:
        gl = by_gl.get(ann.name)
        p = ann.model_copy()
        if gl is None:
            p.declared = False
            warnings.append(
                ShaderDiagnostic(
                    severity="warning",
                    code="JC001",
                    message=f"@param «{ann.name}»: такого uniform нет в шейдере (опечатка или он не используется).",
                    source="jclarity",
                )
            )
        else:
            p.gl_type = gl.gl_type
            ui_type = _GL_TO_UI.get(gl.gl_type)
            if ui_type is None or gl.is_sampler:
                # Сэмплеры и неподдерживаемые типы в UI не показываем.
                continue
            # Согласуем тип аннотации с реальным типом uniform.
            if p.type == "color":
                if gl.gl_type not in ("vec3", "vec4"):
                    p.type = ui_type
            elif p.type != ui_type:
                p.type = ui_type
            n = components_of(gl.gl_type)
            if n > 1:
                if not isinstance(p.default, list):
                    p.default = default_for_type(p.type)
                p.default = (list(p.default) + [1.0] * n)[:n]
            elif isinstance(p.default, list):
                p.default = default_for_type(p.type)
        used.add(ann.name)
        result.append(p)

    for u in gl_uniforms:
        if u.name in used or u.name in BUILTIN_UNIFORMS or u.is_sampler or u.array_size:
            continue
        ui_type = _GL_TO_UI.get(u.gl_type)
        if ui_type is None:
            continue
        result.append(
            UniformParam(
                name=u.name,
                type=ui_type,
                default=default_for_type(ui_type),
                min_val=0.0 if ui_type in ("float", "int", "vec2", "vec3", "vec4") else None,
                max_val=1.0 if ui_type in ("float", "vec2", "vec3", "vec4") else (10.0 if ui_type == "int" else None),
                step=0.01 if ui_type != "int" else 1.0,
                label=u.name,
                gl_type=u.gl_type,
            )
        )
    return result, warnings
