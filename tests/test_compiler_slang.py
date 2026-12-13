"""Компилятор на настоящем slangc: все примеры, диагностика, режимы GLSL, кэш, общая библиотека."""

from pathlib import Path

import pytest

from jclarity.compiler import ShaderLanguage, SlangCompiler

pytestmark = pytest.mark.slang


@pytest.fixture(scope="module")
def comp():
    return SlangCompiler(use_cache=False)


def shipped(shaders_dir):
    return sorted([*shaders_dir.glob("*.slang"), *shaders_dir.glob("*.glsl")])


def corpus(fixtures):
    return sorted((fixtures / "corpus").glob("*.*"))


def test_every_shipped_shader_compiles(comp, shaders_dir):
    files = shipped(shaders_dir)
    assert len(files) >= 10
    for f in files:
        r = comp.compile_file(f)
        assert r.success, f"{f.name}: {r.error_summary()}"
        assert r.webgl2_source.startswith("#version 300 es") and r.desktop_source.startswith("#version 330 core")
        assert not [d for d in r.diagnostics if d.severity == "error"]


def test_corpus_compiles_in_every_mode(comp, fixtures, shaders_dir):
    modes = set()
    for f in corpus(fixtures):
        r = comp.compile_file(f)
        assert r.success, f"{f.name}: {r.error_summary()}"
        modes.add(r.mode)
    assert modes == {"slang", "glsl", "glsl-legacy", "shadertoy"}


def test_error_has_precise_position_and_message(comp):
    src = "uniform Sampler2D t;\nstruct I { float2 v : TEXCOORD0; };\n[shader(\"fragment\")]\nfloat4 fragmentMain(I i) : SV_Target\n{\n    return nope;\n}\n"
    r = comp.compile(src)
    assert not r.success and r.webgl2_source == ""
    d = r.errors[0]
    assert d.line == 6 and d.column == 12 and d.end_column > d.column
    assert "nope" in d.full_message and d.message == "undefined identifier"      # имя идентификатора видно в тексте для людей


def test_shadertoy_error_line_maps_to_user_source(comp):
    toy = "void mainImage(out vec4 fragColor, in vec2 fragCoord)\n{\n    fragColor = vec4(notDefined, 0.0, 0.0, 1.0);\n}\n"
    r = comp.compile(toy, ShaderLanguage.GLSL)
    assert r.mode == "shadertoy" and not r.success
    assert r.errors[0].line == 3                      # а не 3 + длина префикса-обёртки


def test_missing_entry_point_is_explained(comp):
    r = comp.compile("float4 helper() { return 0; }")
    assert not r.success and r.errors[0].code == "JC002" and "fragment" in r.errors[0].message


def test_unknown_param_warns_but_compiles(comp):
    src = open(Path(__file__).parent.parent / "shaders" / "passthrough.slang", encoding="utf-8").read() + "\n// @param u_typo float default=1\n"
    r = comp.compile(src)
    assert r.success
    w = [d for d in r.diagnostics if d.code == "JC001"]
    assert w and w[0].severity == "warning" and w[0].line == src.count("\n")      # привязано к строке аннотации


def test_param_defaults_come_from_annotations(comp, shaders_dir):
    r = comp.compile_file(shaders_dir / "film_grade.slang")
    d = {u.name: u.default for u in r.uniforms}
    assert d["u_contrast"] == 1.15 and d["u_saturation"] == 1.1


def test_color_and_bool_param_types(comp, shaders_dir):
    r = comp.compile_file(shaders_dir / "duotone.glsl")
    by = {u.name: u for u in r.uniforms}
    assert by["u_shadow"].type == "color" and by["u_shadow"].gl_type == "vec3" and len(by["u_shadow"].default) == 3


def test_cache_hit_is_much_faster(shaders_dir):
    c = SlangCompiler(use_cache=True)
    src = (shaders_dir / "blur.slang").read_text(encoding="utf-8") + "\n// cache-test-1\n"
    a, b = c.compile(src), c.compile(src)
    assert not a.cache_hit and b.cache_hit and b.compile_time_ms < a.compile_time_ms / 5 and b.webgl2_source == a.webgl2_source


def test_library_change_invalidates_cache(root):
    lib = root / "shaders" / "lib" / "common.slang"
    original = lib.read_text(encoding="utf-8")
    c = SlangCompiler(use_cache=True)
    src = '#include "lib/common.slang"\nuniform Sampler2D u_input_tex;\nstruct I { float2 v : TEXCOORD0; };\n[shader("fragment")]\nfloat4 fragmentMain(I i) : SV_Target { return float4(luma3(u_input_tex.Sample(i.v).rgb).xxx, 1); }\n'
    first = c.compile(src)
    try:
        lib.write_text(original + "\n// changed library\n", encoding="utf-8")
        second = c.compile(src)
    finally:
        lib.write_text(original, encoding="utf-8")
    assert first.success and second.success and not second.cache_hit


def test_slang_missing_is_reported_not_raised():
    r = SlangCompiler(slangc_path="/no/such/slangc", use_cache=False)
    # явный несуществующий путь → поиск продолжается по PATH/.tools; сообщение понятное, исключений нет
    res = r.compile("float4 fragmentMain() : SV_Target { return 0; }")
    assert isinstance(res.success, bool)
