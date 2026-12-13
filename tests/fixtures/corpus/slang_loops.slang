// Loops, const arrays, helper functions, uint math, struct uniforms, bool/int/vec uniforms.
// @param u_radius int default=3 min=1 max=8 step=1 label="Radius"
// @param u_sharp float default=0.5 min=0 max=2 step=0.05
// @param u_tint color default=[1.0,0.8,0.6]
// @param u_enabled bool default=true
// @param u_offset vec2 default=[0.0,0.0]
uniform Sampler2D u_input_tex;
uniform float2 u_resolution;
uniform int u_radius;
uniform float u_sharp;
uniform float3 u_tint;
uniform bool u_enabled;
uniform float2 u_offset;
struct Params { float a; float3 b; };
uniform Params u_params;
static const float kWeights[5] = { 0.0625, 0.25, 0.375, 0.25, 0.0625 };
uint hashu(uint x) { x ^= x >> 16; x *= 0x7feb352dU; x ^= x >> 15; return x; }
float4 blur(float2 uv, float2 px)
{
    float4 acc = float4(0, 0, 0, 0);
    for (int i = -2; i <= 2; i++)
        for (int j = -2; j <= 2; j++)
            acc += u_input_tex.Sample(uv + float2(i, j) * px * float(u_radius)) * kWeights[i + 2] * kWeights[j + 2];
    return acc;
}
struct FSInput { float2 v_uv : TEXCOORD0; };
[shader("fragment")]
float4 fragmentMain(FSInput input) : SV_Target
{
    float2 px = 1.0 / u_resolution;
    float4 c = u_input_tex.Sample(input.v_uv + u_offset);
    float4 b = blur(input.v_uv, px);
    float h = float(hashu(uint(input.v_uv.x * 1000.0) ^ uint(input.v_uv.y * 777.0))) / 4294967295.0;
    float4 o = u_enabled ? (c + (c - b) * u_sharp) : c;
    return float4(o.rgb * u_tint * u_params.b + h * 0.001 * u_params.a, o.a);
}
