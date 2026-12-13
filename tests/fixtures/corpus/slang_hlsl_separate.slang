// HLSL-style separate texture + sampler (needs adapter to merge them).
Texture2D u_input_tex;
SamplerState u_sampler;
struct FSInput { float2 v_uv : TEXCOORD0; };
[shader("fragment")]
float4 fragmentMain(FSInput input) : SV_Target
{
    return u_input_tex.Sample(u_sampler, input.v_uv) * float4(1.0, 0.9, 0.8, 1.0);
}
