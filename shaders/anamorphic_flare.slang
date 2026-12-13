// Анаморфный блик (Anamorphic Flare): горизонтальные световые лучи от ярких точек
// @param u_threshold float default=0.72 min=0.2 max=0.98 step=0.02 label="Порог яркости"
// @param u_intensity float default=0.85 min=0.0 max=2.5 step=0.05 label="Яркость блика"
// @param u_tint color default=[0.35,0.72,1.0] label="Цвет блика"
#include "lib/common.slang"

uniform Sampler2D u_input_tex;
uniform float2 u_resolution;
uniform float u_threshold;
uniform float u_intensity;
uniform float3 u_tint;

struct FSInput { float2 v_uv : TEXCOORD0; };

[shader("fragment")]
float4 fragmentMain(FSInput input) : SV_Target
{
    float4 base = u_input_tex.Sample(input.v_uv);
    float px = 3.0 / max(u_resolution.x, 1.0);
    float streak = 0.0;
    for (int i = -6; i <= 6; i++)
    {
        float w = 1.0 - abs(float(i)) / 7.0;
        float2 uv = clamp(input.v_uv + float2(float(i) * px * 3.0, 0.0), float2(0.0, 0.0), float2(1.0, 1.0));
        float l = luma3(u_input_tex.Sample(uv).rgb);
        streak += smoothstep(u_threshold, 1.0, l) * w;
    }
    streak /= 6.5;
    return float4(saturate(base.rgb + u_tint * streak * u_intensity), base.a);
}
