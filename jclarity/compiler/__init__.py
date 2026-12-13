"""Слой компиляции шейдеров: Slang (slangc) → GLSL для WebGL2 и OpenGL 3.30."""

from jclarity.compiler.glsl_adapter import (
    DESKTOP_VERTEX,
    WEBGL2_VERTEX,
    AdapterError,
    adapt_slang_glsl,
)
from jclarity.compiler.metadata import UniformParam, parse_param_annotations
from jclarity.compiler.models import CompileResult, GlUniform, ShaderDiagnostic, ShaderLanguage
from jclarity.compiler.slang_compiler import SlangCompiler, language_for_name

__all__ = [
    "AdapterError",
    "CompileResult",
    "DESKTOP_VERTEX",
    "GlUniform",
    "ShaderDiagnostic",
    "ShaderLanguage",
    "SlangCompiler",
    "UniformParam",
    "WEBGL2_VERTEX",
    "adapt_slang_glsl",
    "language_for_name",
    "parse_param_annotations",
]
