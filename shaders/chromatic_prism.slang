// Призма: радиальная хроматическая аберрация от центра к краям
// @param u_strength float default=0.015 min=0.0 max=0.06 step=0.001 label="Сила призмы"
// @param u_falloff float default=1.5 min=0.5 max=3.0 step=0.1 label="Спад от центра"
uniform Sampler2D u_input_tex;
uniform float u_strength;
uniform float u_falloff;

struct FSInput { float2 v_uv : TEXCOORD0; };

[shader("fragment")]
float4 fragmentMain(FSInput input) : SV_Target
{
    float2 dir = input.v_uv - 0.5;
    float dist = pow(max(length(dir) * 2.0, 0.0001), u_falloff);
    float2 offset = dir * dist * u_strength;
    float r = u_input_tex.Sample(input.v_uv + offset).r;
    float g = u_input_tex.Sample(input.v_uv).g;
    float b = u_input_tex.Sample(input.v_uv - offset).b;
    float a = u_input_tex.Sample(input.v_uv).a;
    return float4(r, g, b, a);
}
