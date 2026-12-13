// Sampler2D methods: SampleLevel / GetDimensions / Load, SV_Position usage.
uniform Sampler2D u_input_tex;
uniform float u_time;
struct FSInput { float2 v_uv : TEXCOORD0; float4 pos : SV_Position; };
[shader("fragment")]
float4 fragmentMain(FSInput input) : SV_Target
{
    uint w, h;
    u_input_tex.GetDimensions(w, h);
    float4 a = u_input_tex.SampleLevel(input.v_uv, 0.0);
    int2 ip = int2(input.pos.xy);
    float checker = float((ip.x / 16 + ip.y / 16) & 1);
    return float4(lerp(a.rgb, a.rgb * 0.5, checker), a.a + 0.0 * float(w + h) + 0.0 * u_time);
}
