// Мягкое свечение (Bloom): выделение светлых областей и ореол
// @param u_threshold float default=0.65 min=0.0 max=1.0 step=0.02 label="Порог яркости"
// @param u_intensity float default=0.9 min=0.0 max=3.0 step=0.05 label="Сила свечения"
// @param u_radius float default=4.0 min=0.5 max=16.0 step=0.5 label="Радиус ореола"
#include "lib/common.slang"

uniform Sampler2D u_input_tex;
uniform float2 u_resolution;
uniform float u_threshold;
uniform float u_intensity;
uniform float u_radius;

struct FSInput { float2 v_uv : TEXCOORD0; };

[shader("fragment")]
float4 fragmentMain(FSInput input) : SV_Target
{
    float4 base = u_input_tex.Sample(input.v_uv);
    float2 px = u_radius / u_resolution;
    float3 glow = float3(0.0, 0.0, 0.0);
    float total = 0.0;
    for (int j = -2; j <= 2; j++)
    {
        for (int i = -2; i <= 2; i++)
        {
            float w = 1.0 / (1.0 + float(i * i + j * j));
            float3 s = u_input_tex.Sample(input.v_uv + float2(i, j) * px).rgb;
            float l = luma3(s);
            float mask = smoothstep(u_threshold, min(1.0, u_threshold + 0.25), l);
            glow += s * mask * w;
            total += w;
        }
    }
    glow /= max(total, 0.001);
    return float4(saturate(base.rgb + glow * u_intensity), base.a);
}
