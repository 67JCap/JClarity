"""Препроцессор GLSL (Shadertoy/устаревший синтаксис), определение точки входа, @param и параметры UI."""

from jclarity.compiler.metadata import parse_param_annotations
from jclarity.compiler.models import GlUniform
from jclarity.compiler.params import build_ui_params
from jclarity.compiler.preprocess import SHADERTOY_PRELUDE, detect_slang_entry, prepare_glsl


def test_shadertoy_detected_and_wrapped():
    src = "void mainImage(out vec4 fragColor, in vec2 fragCoord) { fragColor = vec4(1.0); }\n"
    p = prepare_glsl(src)
    assert p.mode == "shadertoy"
    assert p.line_offset == SHADERTOY_PRELUDE.count("\n")
    assert p.text.rstrip().endswith("}") and "void main()" in p.text and "mainImage(o_shadertoy_color" in p.text


def test_legacy_glsl_upgraded_and_line_count_preserved():
    src = "precision mediump float;\nvarying vec2 v_uv;\nuniform sampler2D t;\nvoid main() {\n  gl_FragColor = texture2D(t, v_uv);\n}\n"
    p = prepare_glsl(src)
    assert p.mode == "glsl-legacy" and p.line_offset == 1
    assert "varying" not in p.text and "gl_FragColor" not in p.text and "texture2D" not in p.text
    assert p.text.count("\n") == src.count("\n") + p.line_offset


def test_modern_glsl_untouched():
    src = "uniform sampler2D u;\nin vec2 v_uv;\nout vec4 c;\nvoid main(){ c = texture(u, v_uv); }\n"
    p = prepare_glsl(src)
    assert p.mode == "glsl" and p.text == src and p.line_offset == 0


def test_entry_detection():
    assert detect_slang_entry('[shader("fragment")]\nfloat4 myMain(float2 uv : TEXCOORD0) : SV_Target { return 0; }') == "myMain"
    assert detect_slang_entry('// [shader("fragment")] in a comment\nfloat4 x() { return 0; }') == "fragmentMain"
    assert detect_slang_entry("nothing here", default="foo") == "foo"


def test_param_annotations_all_types():
    src = '''
// @param u_gain float default=1.5 min=0 max=3 step=0.05 label="Gain"
// @param u_n int default=3 min=1 max=8
// @param u_on bool default=true
// @param u_tint color default=[1.0,0.5,0.25] label="Tint"
// @param u_off vec2 default=[0.1,0.2] min=-1 max=1
/// @param u_triple_slash float default=2
'''
    ps = {p.name: p for p in parse_param_annotations(src)}
    assert ps["u_gain"].default == 1.5 and ps["u_gain"].max_val == 3.0 and ps["u_gain"].label == "Gain"
    assert ps["u_n"].type == "int" and ps["u_n"].default == 3
    assert ps["u_on"].type == "bool" and ps["u_on"].default is True
    assert ps["u_tint"].type == "color" and ps["u_tint"].default == [1.0, 0.5, 0.25]
    assert ps["u_off"].type == "vec2" and ps["u_off"].min_val == -1.0
    assert ps["u_triple_slash"].default == 2.0


def test_ui_params_merge_with_real_uniforms():
    ann = parse_param_annotations("// @param u_tint color default=[1,0,0]\n// @param u_missing float default=1\n")
    gl = [GlUniform(name="u_tint", gl_type="vec4"), GlUniform(name="u_time", gl_type="float"),
          GlUniform(name="u_input_tex", gl_type="sampler2D", is_sampler=True), GlUniform(name="u_extra", gl_type="float")]
    params, warnings = build_ui_params(ann, gl)
    by = {p.name: p for p in params}
    assert by["u_tint"].type == "color" and len(by["u_tint"].default) == 4        # дополнена до vec4
    assert "u_time" not in by and "u_input_tex" not in by                          # встроенные скрыты
    assert "u_extra" in by and by["u_extra"].max_val == 1.0                        # без аннотации → 0..1
    assert by["u_missing"].declared is False and warnings and warnings[0].code == "JC001"
