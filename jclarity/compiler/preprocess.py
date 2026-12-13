"""Подготовка исходника перед отправкой в Slang.

* **Slang** — без изменений.
* **GLSL (современный)** — без изменений (``-lang glsl``).
* **GLSL (устаревший, WebGL1/GLSL 1.20)** — ``varying``/``gl_FragColor``/``texture2D`` переписываются
  на современный синтаксис, потому что Slang-фронтенд GLSL их не понимает.
* **Shadertoy** — если есть ``mainImage(...)`` и нет ``main()``, код оборачивается: добавляются
  uniform-ы JClarity и макросы ``iTime``/``iResolution``/``iChannel0``/…

Преобразования либо сохраняют число строк, либо добавляют префикс известной длины
(``line_offset``): по нему номера строк в диагностике возвращаются к коду пользователя.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

DEFAULT_SLANG_ENTRY = "fragmentMain"

_SLANG_ENTRY_RE = re.compile(
    r"\[\s*shader\s*\(\s*\"fragment\"\s*\)\s*\]"  # [shader("fragment")]
    r"(?:\s*\[[^\]]*\])*"  # другие атрибуты
    r"[^(){};]*?\b(?P<name>[A-Za-z_]\w*)\s*\(",  # тип и имя функции
    re.S,
)

_HAS_MAIN_RE = re.compile(r"\bvoid\s+main\s*\(")
_HAS_MAINIMAGE_RE = re.compile(r"\bvoid\s+mainImage\s*\(")
_LEGACY_RE = re.compile(r"\bgl_FragColor\b|\bgl_FragData\b|\bvarying\b|\btexture2D\b|\btexture2DLod\b|\btextureCube\b|\battribute\b")
_COMMENT_LINE_RE = re.compile(r"//[^\n]*")
_COMMENT_BLOCK_RE = re.compile(r"/\*.*?\*/", re.S)

SHADERTOY_PRELUDE = """\
uniform sampler2D u_input_tex;
uniform sampler2D u_source_tex;
uniform float u_time;
uniform vec2 u_resolution;
uniform vec4 u_mouse;
uniform int u_frame;
in vec2 v_uv;
out vec4 o_shadertoy_color;
#define iTime u_time
#define iResolution vec3(u_resolution, 1.0)
#define iMouse u_mouse
#define iFrame u_frame
#define iTimeDelta (1.0 / 60.0)
#define iChannel0 u_input_tex
#define iChannel1 u_source_tex
"""

SHADERTOY_EPILOGUE = """
void main() { mainImage(o_shadertoy_color, v_uv * u_resolution); }
"""

LEGACY_PRELUDE = "out vec4 o_legacy_color;\n"


@dataclass
class PreparedSource:
    text: str
    mode: str  # slang | glsl | glsl-legacy | shadertoy
    line_offset: int = 0
    notes: list[str] = field(default_factory=list)


def _strip_comments(src: str) -> str:
    return _COMMENT_LINE_RE.sub("", _COMMENT_BLOCK_RE.sub(lambda m: "\n" * m.group(0).count("\n"), src))


def detect_slang_entry(source: str, default: str = DEFAULT_SLANG_ENTRY) -> str:
    """Находит имя функции с атрибутом ``[shader("fragment")]``; иначе — ``default``."""
    m = _SLANG_ENTRY_RE.search(_strip_comments(source))
    return m.group("name") if m else default


def prepare_slang(source: str) -> PreparedSource:
    return PreparedSource(text=source, mode="slang")


def _upgrade_legacy(src: str) -> tuple[str, bool]:
    """Построчно (число строк сохраняется) переписывает устаревший синтаксис."""
    uses_frag_color = bool(re.search(r"\bgl_FragColor\b|\bgl_FragData\b", _strip_comments(src)))
    out = src
    out = re.sub(r"\bvarying\b", "in", out)
    out = re.sub(r"^[ \t]*attribute\b", "in", out, flags=re.M)
    out = re.sub(r"\btexture2DLod\s*\(", "textureLod(", out)
    out = re.sub(r"\btexture2DProj\s*\(", "textureProj(", out)
    out = re.sub(r"\btexture2D\s*\(", "texture(", out)
    out = re.sub(r"\btextureCube\s*\(", "texture(", out)
    out = re.sub(r"\bgl_FragData\s*\[\s*0\s*\]", "o_legacy_color", out)
    out = re.sub(r"\bgl_FragColor\b", "o_legacy_color", out)
    return out, uses_frag_color


def prepare_glsl(source: str) -> PreparedSource:
    """Готовит GLSL к компиляции через Slang (``-lang glsl``)."""
    clean = _strip_comments(source)

    if _HAS_MAINIMAGE_RE.search(clean) and not _HAS_MAIN_RE.search(clean):
        prelude_lines = SHADERTOY_PRELUDE.count("\n")
        text = SHADERTOY_PRELUDE + source + ("\n" if not source.endswith("\n") else "") + SHADERTOY_EPILOGUE
        return PreparedSource(
            text=text,
            mode="shadertoy",
            line_offset=prelude_lines,
            notes=["Режим Shadertoy: код оборачивается в main(), доступны iTime, iResolution, iMouse, iFrame, iChannel0."],
        )

    if _LEGACY_RE.search(clean):
        upgraded, needs_out = _upgrade_legacy(source)
        offset = 0
        if needs_out:
            upgraded = LEGACY_PRELUDE + upgraded
            offset = LEGACY_PRELUDE.count("\n")
        return PreparedSource(
            text=upgraded,
            mode="glsl-legacy",
            line_offset=offset,
            notes=["Устаревший синтаксис GLSL (varying / gl_FragColor / texture2D) автоматически обновлён."],
        )

    return PreparedSource(text=source, mode="glsl")
