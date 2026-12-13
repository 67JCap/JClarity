"""Адаптер Slang-GLSL → WebGL2/GL 3.30 на реальных «сырых» выводах slangc (работает без slangc)."""

import re

import pytest

from jclarity.compiler.glsl_adapter import AdapterError, adapt_slang_glsl, build_desktop_fragment, build_webgl2_fragment

RAW = ["passthrough", "stress", "hlsl_separate", "loops", "glsl_loose", "glsl_vulkan_ubo", "shadertoy"]


def raw(fixtures, name):
    return (fixtures / "slang_raw" / f"{name}.raw.glsl").read_text(encoding="utf-8")


@pytest.mark.parametrize("name", RAW)
def test_no_vulkan_only_constructs_survive(fixtures, name):
    body = adapt_slang_glsl(raw(fixtures, name)).body
    assert "layout" not in body                          # row_major/buffer/binding/location — всё удалено
    assert "#version" not in body and "#extension" not in body and "#line" not in body
    assert not re.search(r"\bbuffer\b", body)
    assert "sampler2D(" not in body                       # комбинирование texture+sampler раскрыто
    assert re.search(r"\bvoid\s+main\s*\(", body)


@pytest.mark.parametrize("name", RAW)
def test_uniform_names_are_clean(fixtures, name):
    text = raw(fixtures, name)
    a = adapt_slang_glsl(text)
    assert a.uniforms
    for u in a.uniforms:
        assert not re.search(r"_\d+$", u.name), u.name
    # Имена UBO-инстансов («globalParams_0» …) не должны остаться в коде: обращения раскрыты в плоские uniform-ы.
    instances = re.findall(r"uniform\s+block_\w+\s*\{[^}]*\}\s*(\w+)\s*;", text)
    for inst in instances:
        assert inst not in a.body, f"остался инстанс UBO {inst}"


def test_passthrough_uniforms_and_io(fixtures):
    a = adapt_slang_glsl(raw(fixtures, "passthrough"))
    names = {u.name: u.gl_type for u in a.uniforms}
    assert names == {"u_input_tex": "sampler2D", "u_time": "float", "u_resolution": "vec2", "u_mouse": "vec4", "u_frame": "int", "u_gain": "float"}
    assert "in vec2 v_uv;" in a.body and "out vec4 o_color;" in a.body
    assert "uniform float u_gain;" in a.body and "u_gain_0" not in a.body


def test_hlsl_separate_texture_and_sampler_merged(fixtures):
    a = adapt_slang_glsl(raw(fixtures, "hlsl_separate"))
    assert [(u.name, u.gl_type) for u in a.uniforms] == [("u_input_tex", "sampler2D")]
    assert "uniform sampler2D u_input_tex;" in a.body
    assert "texture(u_input_tex, (v_uv))" in a.body          # sampler2D(tex, samp) → tex
    assert "u_sampler" not in a.body and "texture2D" not in a.body


def test_stress_arrays_bool_matrix_and_get_dimensions(fixtures):
    a = adapt_slang_glsl(raw(fixtures, "stress"))
    types = {u.name: (u.gl_type, u.array_size) for u in a.uniforms}
    assert types["u_flag"] == ("bool", None) and types["u_palette"] == ("vec4", 4) and types["u_mat"][0].startswith("mat3")
    assert types["u_extra"] == ("float", None) and types["u_count"] == ("int", None)      # из второго UBO (cbuffer)
    assert "uint(textureSize" in a.body                                                   # int → uint исправлено


def test_two_ubo_blocks_and_duplicate_structs_removed(fixtures):
    a = adapt_slang_glsl(raw(fixtures, "stress"))
    assert "struct GlobalParams" not in a.body and "SLANG_ParameterGroup" not in a.body


def test_struct_uniform_members_accessible(fixtures):
    a = adapt_slang_glsl(raw(fixtures, "loops"))
    assert any(u.name == "u_params" for u in a.uniforms)
    assert "u_params." in a.body


def test_headers_per_target(fixtures):
    a = adapt_slang_glsl(raw(fixtures, "passthrough"))
    web, desk = build_webgl2_fragment(a), build_desktop_fragment(a)
    assert web.startswith("#version 300 es\nprecision highp float;")
    assert "precision highp sampler2D;" in web
    assert desk.startswith("#version 330 core\n")


def test_errors_are_explicit():
    with pytest.raises(AdapterError):
        adapt_slang_glsl("")
    with pytest.raises(AdapterError):          # нет цветового выхода
        adapt_slang_glsl("#version 450\nvoid main() {}\n")
    with pytest.raises(AdapterError):          # varying не vec2
        adapt_slang_glsl("layout(location = 0) in vec3 x_0;\nlayout(location = 0) out vec4 o_0;\nvoid main() { o_0 = vec4(x_0, 1.0); }\n")
    with pytest.raises(AdapterError):          # два цветовых выхода (MRT)
        adapt_slang_glsl("layout(location = 0) out vec4 a_0;\nlayout(location = 1) out vec4 b_0;\nvoid main() { a_0 = vec4(1.0); b_0 = vec4(1.0); }\n")
