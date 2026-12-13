"""Серверный GPU-рендерер: тождество, параметры по умолчанию, ориентация, цепочка, прозрачность, типы uniform."""

import numpy as np
import pytest

from jclarity.compiler import SlangCompiler
from jclarity.media.gpu_renderer import OffscreenRenderer, RenderPass, coerce_uniform
import jclarity.media.testcard as tc

pytestmark = [pytest.mark.slang, pytest.mark.gpu]

W, H = 320, 180
UV_SHADER = 'struct I { float2 v : TEXCOORD0; };\n[shader("fragment")]\nfloat4 fragmentMain(I i) : SV_Target { return float4(i.v.x, i.v.y, 0.0, 1.0); }\n'


@pytest.fixture(scope="module")
def comp():
    return SlangCompiler()


def make_pass(comp, source, params=None, key="p"):
    r = comp.compile(source)
    assert r.success, r.error_summary()
    return RenderPass(key=key, fragment_source=r.desktop_source, gl_uniforms=r.gl_uniforms, params=params or {})


def passthrough(shaders_dir):
    return (shaders_dir / "passthrough.slang").read_text(encoding="utf-8")


def test_identity_is_bit_exact(comp, shaders_dir):
    card = tc.testcard_rgba(W, H)
    with OffscreenRenderer(W, H, [make_pass(comp, passthrough(shaders_dir), {"u_gain": 1.0})]) as r:
        out = r.render(card)
    assert out.shape == card.shape and np.array_equal(out, card)


def test_orientation_matches_the_browser_convention(comp):
    """v_uv (0,0) — левый нижний угол: верхняя строка массива имеет v≈1, правый столбец — u≈1."""
    with OffscreenRenderer(W, H, [make_pass(comp, UV_SHADER)]) as r:
        out = r.render(tc.testcard_rgba(W, H))
    assert out[0, W // 2, 1] >= 250 and out[-1, W // 2, 1] <= 5
    assert out[H // 2, 0, 0] <= 5 and out[H // 2, -1, 0] >= 250


def test_gain_param_applies(comp, shaders_dir):
    card = tc.testcard_rgba(W, H)
    with OffscreenRenderer(W, H, [make_pass(comp, passthrough(shaders_dir), {"u_gain": 0.5})]) as r:
        half = r.render(card)
    ratio = half[..., :3].sum() / card[..., :3].astype(float).sum()
    assert 0.49 < ratio < 0.51


def test_omitted_params_do_not_produce_a_black_frame(shaders_dir):
    """Регрессия 0.1: без params все uniform были 0 → u_gain=0 → чёрный кадр. Теперь действует @param default."""
    from jclarity.pipeline.engine import PipelineEngine
    from jclarity.pipeline.models import PipelineSpec, ShaderPassSpec

    eng = PipelineEngine()
    spec = PipelineSpec(passes=[ShaderPassSpec(id="a", shader_name="passthrough.slang")])
    passes, _res, errors = eng.build_render_passes(spec)
    assert not errors and passes[0].params["u_gain"] == 1.0
    with OffscreenRenderer(W, H, passes) as r:
        out = r.render(tc.testcard_rgba(W, H))
    assert out[..., :3].mean() > 50


def test_multi_pass_chain_and_flatten(comp, shaders_dir):
    p = lambda k: make_pass(comp, passthrough(shaders_dir), {"u_gain": 0.9}, k)  # noqa: E731
    with OffscreenRenderer(W, H, [p("a"), p("b"), p("c")]) as r:          # нечётное число проходов: проверка ping-pong
        out = r.render(tc.testcard_rgba(W, H))
    expected = tc.testcard_rgba(W, H)[..., :3].astype(float) * 0.9 ** 3
    assert np.abs(out[..., :3].astype(float) - expected).max() <= 2.5

    alpha_card = tc.testcard_rgba(W, H, "alpha")
    assert alpha_card[0, 0, 3] == 0                                        # угол прозрачный
    with OffscreenRenderer(W, H, [make_pass(comp, passthrough(shaders_dir), {"u_gain": 1.0})], flatten_bg=(1.0, 0.0, 0.0)) as r:
        flat = r.render(alpha_card)
    assert tuple(flat[0, 0]) == (255, 0, 0, 255)                           # прозрачность «запечена» на красный фон


TYPED_SHADER = """
uniform Sampler2D u_input_tex;
uniform int u_mode;        // 1 — инверсия
uniform bool u_swap;       // true — поменять местами R и B
uniform float2 u_shift;    // сдвиг выборки (в UV)
uniform float3 u_tint;
struct I { float2 v : TEXCOORD0; };
[shader("fragment")]
float4 fragmentMain(I i) : SV_Target
{
    float4 c = u_input_tex.Sample(i.v + u_shift);
    float3 rgb = u_swap ? c.bgr : c.rgb;
    if (u_mode == 1) rgb = 1.0 - rgb;
    return float4(rgb * u_tint, 1.0);
}
"""


def test_typed_uniforms_int_bool_vec(comp):
    """int/bool/vec2/vec3 задаются правильными GL-функциями (в версии 0.1 всё уходило в uniform1f и молча игнорировалось)."""
    card = tc.testcard_rgba(W, H)
    red_bar = card[20, int(W * 5.5 / 7)]                        # красная полоса SMPTE ≈ (235, 16, 16)
    assert red_bar[0] > 200 and red_bar[1] < 40

    def run(**params):
        base = {"u_mode": 0, "u_swap": False, "u_shift": [0, 0], "u_tint": [1, 1, 1]}
        with OffscreenRenderer(W, H, [make_pass(comp, TYPED_SHADER, {**base, **params})]) as r:
            return r.render(card)[20, int(W * 5.5 / 7)].astype(int)

    plain = run()
    assert abs(plain[0] - red_bar[0]) <= 1                       # базовый случай: без изменений
    assert run(u_swap=True)[2] > 200 and run(u_swap=True)[0] < 40             # bool
    assert abs(run(u_mode=1)[0] - (255 - red_bar[0])) <= 1                    # int
    tinted = run(u_tint=[0.0, 1.0, 0.0])                                      # vec3
    assert tinted[0] == 0 and tinted[2] == 0
    assert (run(u_shift=[0.5, 0.0]) != plain).any()                           # vec2: выборка сместилась в другую полосу


def test_coerce_uniform_rules():
    assert coerce_uniform("float", "1.5") == 1.5 and coerce_uniform("int", 2.6) == 3 and coerce_uniform("bool", 1) is True
    assert coerce_uniform("vec3", 0.5) == (0.5, 0.5, 0.5) and coerce_uniform("vec4", [1, 0, 0]) == (1.0, 0.0, 0.0, 1.0)
    assert coerce_uniform("vec2", [1]) == (1.0, 1.0) and coerce_uniform("ivec2", [1.2, 2.7]) == (1, 3)
    assert coerce_uniform("float", [2, 3], array_size=2) == [2.0, 3.0]
    assert len(coerce_uniform("mat3", None)) == 9


def test_wrong_frame_shape_is_rejected(comp, shaders_dir):
    with OffscreenRenderer(W, H, [make_pass(comp, passthrough(shaders_dir))]) as r:
        with pytest.raises(ValueError):
            r.render(np.zeros((10, 10, 4), dtype=np.uint8))
