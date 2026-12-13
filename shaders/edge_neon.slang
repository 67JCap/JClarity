// Sobel edge detection + neon glow (Slang)
// @param u_edge_strength float default=1.5 min=0.1 max=5.0 step=0.1 label="Edge Strength"
// @param u_mix_original float default=0.35 min=0.0 max=1.0 step=0.05 label="Mix Original"

uniform Sampler2D u_input_tex;
uniform float u_time;
uniform float2 u_resolution;
uniform float4 u_mouse;
uniform int u_frame;
uniform float u_edge_strength;
uniform float u_mix_original;

struct FSInput
{
    float2 v_uv : TEXCOORD0;
};

float lumaAt(float2 uv)
{
    float3 c = u_input_tex.Sample(uv).rgb;
    return dot(c, float3(0.299, 0.587, 0.114));
}

[shader("fragment")]
float4 fragmentMain(FSInput input) : SV_Target
{
    float2 px = 1.0 / max(u_resolution, float2(1.0, 1.0));
    float tl = lumaAt(input.v_uv + float2(-px.x,  px.y));
    float tc = lumaAt(input.v_uv + float2(  0.0,  px.y));
    float tr = lumaAt(input.v_uv + float2( px.x,  px.y));
    float ml = lumaAt(input.v_uv + float2(-px.x,   0.0));
    float mr = lumaAt(input.v_uv + float2( px.x,   0.0));
    float bl = lumaAt(input.v_uv + float2(-px.x, -px.y));
    float bc = lumaAt(input.v_uv + float2(  0.0, -px.y));
    float br = lumaAt(input.v_uv + float2( px.x, -px.y));

    float gx = -tl - 2.0 * ml - bl + tr + 2.0 * mr + br;
    float gy = -tl - 2.0 * tc - tr + bl + 2.0 * bc + br;
    float edge = clamp(length(float2(gx, gy)) * u_edge_strength, 0.0, 1.0);

    float3 neon = float3(0.1, 0.85, 1.0) * edge + float3(0.95, 0.2, 0.7) * (edge * edge);
    float3 orig = u_input_tex.Sample(input.v_uv).rgb;
    float3 out_col = lerp(neon, orig + neon, u_mix_original);
    return float4(saturate(out_col), 1.0);
}
