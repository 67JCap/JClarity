"""Шаблоны новых шейдеров для песочницы и AI-агентов."""

from __future__ import annotations

from typing import Any

SLANG_TEMPLATE = '''// Новый шейдер JClarity (Slang)
// @param u_amount float default=1.0 min=0.0 max=2.0 step=0.01 label="Сила эффекта"
// @param u_tint color default=[1.0,0.9,0.8] label="Оттенок"

// Встроенные uniform-ы (задаёт JClarity):
uniform Sampler2D u_input_tex;   // вход текущего прохода
uniform Sampler2D u_source_tex;  // исходный кадр (до всех проходов)
uniform float u_time;            // время, с
uniform int u_frame;             // номер кадра
uniform float2 u_resolution;     // размер кадра в пикселях
uniform float4 u_mouse;          // мышь: xy — позиция, zw — позиция клика (пиксели)

// Ваши параметры (появятся в UI как слайдеры):
uniform float u_amount;
uniform float3 u_tint;

struct FSInput
{
    float2 v_uv : TEXCOORD0;   // (0,0) — левый нижний угол кадра
};

[shader("fragment")]
float4 fragmentMain(FSInput input) : SV_Target
{
    float4 c = u_input_tex.Sample(input.v_uv);
    float3 graded = lerp(c.rgb, c.rgb * u_tint, u_amount);
    return float4(graded, c.a);
}
'''

GLSL_TEMPLATE = '''// Новый шейдер JClarity (GLSL, компилируется через Slang)
// @param u_amount float default=1.0 min=0.0 max=2.0 step=0.01 label="Сила эффекта"
// @param u_tint color default=[1.0,0.9,0.8] label="Оттенок"

uniform sampler2D u_input_tex;   // вход текущего прохода
uniform sampler2D u_source_tex;  // исходный кадр (до всех проходов)
uniform float u_time;
uniform int u_frame;
uniform vec2 u_resolution;
uniform vec4 u_mouse;

uniform float u_amount;
uniform vec3 u_tint;

in vec2 v_uv;          // (0,0) — левый нижний угол кадра
out vec4 fragColor;

void main() {
    vec4 c = texture(u_input_tex, v_uv);
    vec3 graded = mix(c.rgb, c.rgb * u_tint, u_amount);
    fragColor = vec4(graded, c.a);
}
'''

SHADERTOY_TEMPLATE = '''// Шейдер в стиле Shadertoy (компилируется через Slang)
// Доступны: iTime, iResolution, iMouse, iFrame, iChannel0 (вход), iChannel1 (исходный кадр)
// @param u_speed float default=1.0 min=0.0 max=4.0 step=0.05 label="Скорость"

uniform float u_speed;

void mainImage(out vec4 fragColor, in vec2 fragCoord)
{
    vec2 uv = fragCoord / iResolution.xy;
    vec3 base = texture(iChannel0, uv).rgb;
    vec3 wave = 0.5 + 0.5 * cos(iTime * u_speed + uv.xyx * 6.2831 + vec3(0.0, 2.0, 4.0));
    fragColor = vec4(mix(base, base * wave, 0.6), 1.0);
}
'''


def get_templates() -> list[dict[str, Any]]:
    return [
        {
            "id": "slang",
            "label": "Slang — цветокоррекция",
            "language": "slang",
            "extension": ".slang",
            "source": SLANG_TEMPLATE,
        },
        {
            "id": "glsl",
            "label": "GLSL — цветокоррекция",
            "language": "glsl",
            "extension": ".glsl",
            "source": GLSL_TEMPLATE,
        },
        {
            "id": "shadertoy",
            "label": "Shadertoy (mainImage)",
            "language": "glsl",
            "extension": ".glsl",
            "source": SHADERTOY_TEMPLATE,
        },
    ]
