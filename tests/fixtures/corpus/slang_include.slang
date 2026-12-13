#include "lib/common.slang"
uniform Sampler2D u_input_tex;
struct FSInput { float2 v_uv : TEXCOORD0; };
[shader("fragment")]
float4 fragmentMain(FSInput input) : SV_Target
{
    float3 c = u_input_tex.Sample(input.v_uv).rgb;
    return float4(luma3(c).xxx, 1.0);
}
