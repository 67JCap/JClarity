// Generator shader: ignores the input texture entirely (checks that missing sampler is OK).
// @param u_scale float default=8 min=1 max=64 step=1
uniform float u_scale;
struct FSInput { float2 uv : TEXCOORD0; };
[shader("fragment")]
float4 fragmentMain(FSInput input) : SV_Target
{
    float2 g = floor(input.uv * u_scale);
    float k = fmod(g.x + g.y, 2.0);
    return float4(k, input.uv.x, input.uv.y, 1.0);
}
