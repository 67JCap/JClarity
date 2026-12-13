// Чёрно-белое кино (B&W): микшер каналов и контраст
// @param u_contrast float default=1.18 min=0.5 max=2.2 step=0.05 label="Контраст"
// @param u_red_w float default=0.30 min=0.0 max=1.0 step=0.05 label="Красный канал"
// @param u_green_w float default=0.59 min=0.0 max=1.0 step=0.05 label="Зелёный канал"
// @param u_blue_w float default=0.11 min=0.0 max=1.0 step=0.05 label="Синий канал"
uniform Sampler2D u_input_tex;
uniform float u_contrast;
uniform float u_red_w;
uniform float u_green_w;
uniform float u_blue_w;

struct FSInput { float2 v_uv : TEXCOORD0; };

[shader("fragment")]
float4 fragmentMain(FSInput input) : SV_Target
{
    float4 tex = u_input_tex.Sample(input.v_uv);
    float sumW = max(u_red_w + u_green_w + u_blue_w, 0.001);
    float g = dot(tex.rgb, float3(u_red_w, u_green_w, u_blue_w) / sumW);
    g = saturate((g - 0.5) * u_contrast + 0.5);
    return float4(g, g, g, tex.a);
}
