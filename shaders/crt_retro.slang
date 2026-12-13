// Retro CRT + chromatic aberration + scanlines (Slang)
// @param u_aberration float default=0.004 min=0.0 max=0.03 step=0.001 label="Aberration"
// @param u_scanlines float default=0.25 min=0.0 max=1.0 step=0.02 label="Scanlines"
// @param u_curvature float default=0.12 min=0.0 max=0.5 step=0.02 label="Curvature"

uniform Sampler2D u_input_tex;
uniform float u_time;
uniform float2 u_resolution;
uniform float4 u_mouse;
uniform int u_frame;
uniform float u_aberration;
uniform float u_scanlines;
uniform float u_curvature;

struct FSInput
{
    float2 v_uv : TEXCOORD0;
};

[shader("fragment")]
float4 fragmentMain(FSInput input) : SV_Target
{
    float2 uv = input.v_uv * 2.0 - 1.0;
    uv *= 1.0 + u_curvature * dot(uv, uv);
    uv = uv * 0.5 + 0.5;

    if (uv.x < 0.0 || uv.x > 1.0 || uv.y < 0.0 || uv.y > 1.0)
        return float4(0.0, 0.0, 0.0, 1.0);

    float r = u_input_tex.Sample(uv + float2(u_aberration, 0.0)).r;
    float g = u_input_tex.Sample(uv).g;
    float b = u_input_tex.Sample(uv - float2(u_aberration, 0.0)).b;
    float3 col = float3(r, g, b);

    float scan = sin(uv.y * u_resolution.y * 1.5 + u_time * 4.0) * 0.5 + 0.5;
    col *= lerp(1.0, 0.72 + 0.28 * scan, u_scanlines);

    return float4(col, 1.0);
}
