Texture2D u_input_tex;
SamplerState u_sampler;
uniform bool u_flag;
uniform float4 u_palette[4];
uniform float3x3 u_mat;
cbuffer Extra { float u_extra; int u_count; };
struct FSInput { float2 v_uv : TEXCOORD0; float4 pos : SV_Position; };
[shader("fragment")]
float4 fragmentMain(FSInput input) : SV_Target
{
    uint w, h; u_input_tex.GetDimensions(w, h);
    float4 a = u_input_tex.Sample(u_sampler, input.v_uv);
    float4 b = u_input_tex.Load(int3(int2(input.pos.xy) % int2(w, h), 0));
    if (a.a < 0.001) discard;
    float3 m = mul(u_mat, a.rgb);
    float4 c = u_flag ? u_palette[u_count & 3] : float4(m, 1);
    return (a + b) * 0.5 * c * u_extra + ddx(a.r);
}
