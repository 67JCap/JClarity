"""Адаптер «Slang GLSL (Vulkan-диалект, #version 450)» → WebGL2 (ESSL 3.00) и desktop GL 3.30.

Slang для цели ``glsl`` выдаёт код для Vulkan/OpenGL 4.5, который напрямую **не** компилируется ни в
WebGL2, ни в GL 3.3. Адаптер приводит его к переносимому виду:

==============================================  ====================================================
что выдаёт Slang                                что делает адаптер
==============================================  ====================================================
``#version 450`` / ``#extension`` / ``#line``   удаляет, добавляет собственный заголовок
``layout(row_major) uniform;`` / ``buffer;``    удаляет (``buffer`` недопустим в ESSL 3.00)
``layout(binding=N) uniform sampler2D x_0;``    ``uniform sampler2D x;`` (юниты назначает рендерер)
``uniform block_X_0 { float a_0; } inst_0;``    плоские ``uniform float a;``; ``inst_0.a_0`` → ``a``
``uniform texture2D t; uniform sampler s;``     ``uniform sampler2D t;``; ``sampler2D(t, s)`` → ``t``
``layout(location=0) in vec2 input_v_uv_0;``    ``in vec2 v_uv;`` (вершинный шейдер даёт ``v_uv``)
``layout(location=0) out vec4 entryPoint…_0;``  ``out vec4 o_color;``
==============================================  ====================================================

Адаптер работает только с регулярными конструкциями, которые порождает сам Slang, и строго сообщает
об ошибках (``AdapterError``), если встретил то, что не может перенести.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from jclarity.compiler.models import GlUniform

ADAPTER_VERSION = "4"


class AdapterError(Exception):
    def __init__(self, message: str, code: str = "JC100") -> None:
        super().__init__(message)
        self.message = message
        self.code = code


# --- Фиксированный (хостовый) вершинный шейдер: полноэкранный прямоугольник ---------------
WEBGL2_VERTEX = """#version 300 es
in vec2 a_pos;
out vec2 v_uv;
void main() {
    v_uv = a_pos * 0.5 + 0.5;
    gl_Position = vec4(a_pos, 0.0, 1.0);
}
"""

DESKTOP_VERTEX = """#version 330 core
in vec2 a_pos;
out vec2 v_uv;
void main() {
    v_uv = a_pos * 0.5 + 0.5;
    gl_Position = vec4(a_pos, 0.0, 1.0);
}
"""

WEBGL2_HEADER = (
    "#version 300 es\n"
    "precision highp float;\n"
    "precision highp int;\n"
    "precision highp sampler2D;\n"
    "precision highp sampler3D;\n"
    "precision highp samplerCube;\n"
)
DESKTOP_HEADER = "#version 330 core\n"

# --- Регулярные выражения ----------------------------------------------------------------
_DIRECTIVE_RE = re.compile(r"^[ \t]*#[ \t]*(?:version|extension|line)\b[^\n]*\n?", re.M)
_DEFAULT_LAYOUT_RE = re.compile(
    r"^[ \t]*layout\s*\(\s*[\w\s,=]*\)\s*(?:uniform|buffer)\s*;[ \t]*\n?",
    re.M,
)
_LAYOUT_ANY_RE = re.compile(r"\blayout\s*\([^)]*\)\s*")
_QUAL = r"(?:(?:highp|mediump|lowp)\s+)*"
_ARR = r"(?:\[\s*\d+\s*\]\s*)*"

_LOOSE_UNIFORM_RE = re.compile(
    r"(?:\blayout\s*\([^)]*\)\s*)*\buniform\s+" + _QUAL + r"(?P<type>[A-Za-z_]\w*)\s+(?P<name>[A-Za-z_]\w*)\s*(?P<arr>" + _ARR + r");"
)
_UBO_RE = re.compile(
    r"(?:\blayout\s*\([^)]*\)\s*)*\buniform\s+(?P<block>[A-Za-z_]\w*)\s*\{(?P<body>[^{}]*)\}\s*(?P<inst>[A-Za-z_]\w*)?\s*(?P<arr>" + _ARR + r");"
)
_MEMBER_RE = re.compile(r"^\s*" + _QUAL + r"(?P<type>[A-Za-z_]\w*)\s+(?P<name>[A-Za-z_]\w*)\s*(?P<arr>" + _ARR + r")\s*$")
_IO_RE = re.compile(
    r"(?P<layout>\blayout\s*\([^)]*\)\s*)?\b(?P<io>in|out)\s+(?:(?:flat|smooth|noperspective|centroid|highp|mediump|lowp)\s+)*"
    r"(?P<type>[A-Za-z_]\w*)\s+(?P<name>[A-Za-z_]\w*)\s*;"
)
_SAMPLER_CTOR_RE = re.compile(
    r"\bsampler(?:2D|3D|Cube|2DArray)(?:Shadow)?\s*\(\s*(?P<tex>[A-Za-z_]\w*)\s*,\s*(?P<smp>[A-Za-z_]\w*)\s*\)"
)
_SUFFIX_RE = re.compile(r"_\d+$")
# GetDimensions(uint w, uint h) → Slang пишет «(w_0) = textureSize(...).x» (int→uint, допустимо только в GLSL ≥ 4.0).
_UINT_DECL_RE = re.compile(r"\buint\s+([A-Za-z_]\w*)\s*[;=]")
_SIZE_ASSIGN_RE = re.compile(
    r"\(\((?P<var>[A-Za-z_]\w*)\)\s*=\s*(?P<expr>(?:textureSize|imageSize)\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)(?:\.[xyzw]+)?)\)"
)
_LINE_COMMENT_RE = re.compile(r"//[^\n]*")

_TEXTURE_TO_SAMPLER = {
    "texture2D": "sampler2D",
    "texture3D": "sampler3D",
    "textureCube": "samplerCube",
    "texture2DArray": "sampler2DArray",
    "itexture2D": "isampler2D",
    "utexture2D": "usampler2D",
    "itexture3D": "isampler3D",
    "utexture3D": "usampler3D",
}
_STANDALONE_SAMPLERS = {"sampler", "samplerShadow"}


@dataclass
class AdaptedGlsl:
    """Результат адаптации: тело шейдера без заголовка + описание uniform-ов."""

    body: str
    uniforms: list[GlUniform] = field(default_factory=list)


def _clean_name(name: str) -> str:
    """``u_gain_0`` → ``u_gain`` (Slang добавляет числовой суффикс уникализации)."""
    return _SUFFIX_RE.sub("", name)


def _is_sampler_type(gl_type: str) -> bool:
    return gl_type.startswith(("sampler", "isampler", "usampler"))


def _apply_renames(text: str, renames: dict[str, str]) -> str:
    if not renames:
        return text
    pattern = re.compile(r"\b(" + "|".join(re.escape(k) for k in sorted(renames, key=len, reverse=True)) + r")\b")
    return pattern.sub(lambda m: renames[m.group(1)], text)


def _parse_members(body: str, block: str) -> list[tuple[str, str, str]]:
    body = _LINE_COMMENT_RE.sub("", body)
    members: list[tuple[str, str, str]] = []
    for stmt in body.split(";"):
        s = stmt.strip()
        if not s:
            continue
        m = _MEMBER_RE.match(s)
        if not m:
            raise AdapterError(f"Не удалось разобрать член uniform-блока «{block}»: «{s}».", "JC102")
        members.append((m.group("type"), m.group("name"), re.sub(r"\s+", "", m.group("arr"))))
    return members


def _array_size(arr: str) -> int | None:
    sizes = [int(x) for x in re.findall(r"\d+", arr)]
    if not sizes:
        return None
    total = 1
    for s in sizes:
        total *= s
    return total


def adapt_slang_glsl(raw: str) -> AdaptedGlsl:
    """Преобразует вывод ``slangc -target glsl`` в переносимое тело фрагментного шейдера."""
    if not raw or not raw.strip():
        raise AdapterError("Slang вернул пустой GLSL.", "JC101")

    text = raw.replace("\r\n", "\n")
    text = _DIRECTIVE_RE.sub("", text)
    text = _DEFAULT_LAYOUT_RE.sub("", text)

    uniforms: list[GlUniform] = []
    seen_names: set[str] = set()
    renames: dict[str, str] = {}
    dropped_samplers: set[str] = set()

    def _register(name: str, gl_type: str, arr: str) -> str:
        clean = _clean_name(name)
        if clean in seen_names:
            raise AdapterError(f"Конфликт имён uniform: «{clean}» объявлен дважды.", "JC103")
        seen_names.add(clean)
        uniforms.append(
            GlUniform(name=clean, gl_type=gl_type, array_size=_array_size(arr), is_sampler=_is_sampler_type(gl_type))
        )
        return clean

    # 1) Отдельные uniform-ы (сэмплеры, одиночные параметры) — до блоков ----------------------
    def _loose(m: re.Match[str]) -> str:
        type_, name, arr = m.group("type"), m.group("name"), re.sub(r"\s+", "", m.group("arr"))
        if type_ in _STANDALONE_SAMPLERS:
            dropped_samplers.add(name)
            return ""
        gl_type = _TEXTURE_TO_SAMPLER.get(type_, type_)
        clean = _register(name, gl_type, arr)
        renames[name] = clean
        return f"uniform {gl_type} {clean}{arr};"

    text = _LOOSE_UNIFORM_RE.sub(_loose, text)

    # Раздельные texture+sampler (HLSL-стиль) → комбинированный sampler2D.
    def _ctor(m: re.Match[str]) -> str:
        return m.group("tex") if m.group("smp") in dropped_samplers else m.group(0)

    text = _SAMPLER_CTOR_RE.sub(_ctor, text)
    text = _apply_renames(text, renames)

    # 2) Uniform-блоки (std140) → плоские uniform-ы ------------------------------------------
    access_renames: dict[str, str] = {}
    flattened_blocks: list[tuple[str, set[str]]] = []

    def _block(m: re.Match[str]) -> str:
        block, body, inst, arr = m.group("block"), m.group("body"), m.group("inst"), m.group("arr")
        if arr and arr.strip():
            raise AdapterError(f"Массивы uniform-блоков не поддерживаются («{block}»).", "JC104")
        lines: list[str] = []
        member_names: set[str] = set()
        for type_, name, marr in _parse_members(body, block):
            gl_type = _TEXTURE_TO_SAMPLER.get(type_, type_)
            clean = _register(name, gl_type, marr)
            member_names.add(name)
            key = f"{inst}.{name}" if inst else name
            access_renames[key] = clean
            lines.append(f"uniform {gl_type} {clean}{marr};")
        flattened_blocks.append((block, member_names))
        return "\n".join(lines)

    text = _UBO_RE.sub(_block, text)

    if access_renames:
        # «inst_0.member_0» → «member»; допускаем пробелы вокруг точки.
        parts: list[str] = []
        for key in sorted(access_renames, key=len, reverse=True):
            if "." in key:
                inst, member = key.split(".", 1)
                parts.append(rf"\b{re.escape(inst)}\s*\.\s*{re.escape(member)}\b")
            else:
                parts.append(rf"\b{re.escape(key)}\b")
        access_re = re.compile("|".join(f"(?:{p})" for p in parts))

        def _access(m: re.Match[str]) -> str:
            compact = re.sub(r"\s+", "", m.group(0))
            return access_renames.get(compact, m.group(0))

        text = access_re.sub(_access, text)

    # Slang дублирует каждый блок структурой «struct X_0 {...};» — она больше не нужна.
    for block, member_names in flattened_blocks:
        if block.startswith("block_"):
            struct_re = re.compile(r"\bstruct\s+" + re.escape(block[len("block_"):]) + r"\s*\{(?P<body>[^{}]*)\}\s*;\s*\n?")
            sm = struct_re.search(text)
            if sm:
                try:
                    names = {n for _t, n, _a in _parse_members(sm.group("body"), block)}
                except AdapterError:
                    names = set()
                if names == member_names:
                    text = text[: sm.start()] + text[sm.end():]

    # 3) Входы/выходы фрагментного шейдера ---------------------------------------------------
    inputs: list[tuple[str, str]] = []
    outputs: list[tuple[str, str]] = []
    io_renames: dict[str, str] = {}

    def _io(m: re.Match[str]) -> str:
        io, type_, name = m.group("io"), m.group("type"), m.group("name")
        if io == "in":
            if type_ != "vec2":
                raise AdapterError(
                    f"Входной varying «{name}» имеет тип {type_}: поддерживается только float2 (UV, TEXCOORD0).",
                    "JC105",
                )
            inputs.append((type_, name))
            if len(inputs) > 1:
                raise AdapterError(
                    "Поддерживается ровно один входной varying (float2 uv : TEXCOORD0).",
                    "JC106",
                )
            io_renames[name] = "v_uv"
            return "in vec2 v_uv;"
        if type_ != "vec4":
            raise AdapterError(f"Цветовой выход «{name}» должен быть float4/vec4, а не {type_}.", "JC107")
        outputs.append((type_, name))
        if len(outputs) > 1:
            raise AdapterError("Несколько цветовых выходов (MRT) не поддерживаются.", "JC108")
        io_renames[name] = "o_color"
        return "out vec4 o_color;"

    text = _IO_RE.sub(_io, text)
    if not outputs:
        raise AdapterError("У фрагментного шейдера нет цветового выхода (SV_Target / out vec4).", "JC109")
    text = _apply_renames(text, io_renames)

    # 3b) int → uint (ESSL 3.00 и GLSL 3.30 не делают неявных преобразований) ------------------
    uint_vars = {m.group(1) for m in _UINT_DECL_RE.finditer(text)}
    if uint_vars:
        text = _SIZE_ASSIGN_RE.sub(
            lambda m: f"(({m.group('var')}) = uint({m.group('expr')}))" if m.group("var") in uint_vars else m.group(0),
            text,
        )

    # 4) Остатки layout(...) и лишние пустые строки ------------------------------------------
    text = _LAYOUT_ANY_RE.sub("", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip("\n") + "\n"

    if not re.search(r"\bvoid\s+main\s*\(", text):
        raise AdapterError("В итоговом GLSL нет функции main().", "JC110")

    return AdaptedGlsl(body=text, uniforms=uniforms)


def build_webgl2_fragment(adapted: AdaptedGlsl) -> str:
    return WEBGL2_HEADER + adapted.body


def build_desktop_fragment(adapted: AdaptedGlsl) -> str:
    return DESKTOP_HEADER + adapted.body
