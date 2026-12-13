// Bleach Bypass: высокий контраст, стальной блеск и драматичный киноэффект
// @param u_amount float default=0.75 min=0.0 max=1.0 step=0.05 label="Сила эффекта"
// @param u_contrast float default=1.35 min=0.8 max=2.2 step=0.05 label="Жёсткость контраста"
#include "lib/common.slang"

uniform Sampler2D u_input_tex;
uniform float u_amount;
uniform float u_contrast;

struct FSInput { float2 v_uv : TEXCOORD0; };

[shader("fragment")]
float4 fragmentMain(FSInput input) : SV_Target
{
    float4 tex = u_input_tex.Sample(input.v_uv);
    float l = luma3(tex.rgb);
    float3 lum3 = float3(l, l, l);
    float3 overlay = lerp(2.0 * tex.rgb * lum3,
                          1.0 - 2.0 * (1.0 - tex.rgb) * (1.0 - lum3),
                          step(0.5, lum3));
    overlay = saturate((overlay - 0.5) * u_contrast + 0.5);
    float3 desat = saturateColor(overlay, 0.55);
    return float4(saturate(lerp(tex.rgb, desat, u_amount)), tex.a);
}
