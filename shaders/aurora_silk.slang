// Шёлковое сияние (Aurora Silk): пастельные переливающиеся волны и мягкое преломление
// @param u_mix float default=0.45 min=0.0 max=1.0 step=0.02 label="Яркость сияния"
// @param u_speed float default=0.7 min=0.0 max=3.0 step=0.05 label="Скорость волн"
// @param u_refract float default=0.015 min=0.0 max=0.06 step=0.002 label="Мягкое преломление"
// @param u_col1 color default=[0.25,0.92,0.78] label="Цвет 1 (бирюза)"
// @param u_col2 color default=[0.65,0.42,0.98] label="Цвет 2 (лаванда)"
uniform Sampler2D u_input_tex;
uniform float u_time;
uniform float u_mix;
uniform float u_speed;
uniform float u_refract;
uniform float3 u_col1;
uniform float3 u_col2;

struct FSInput { float2 v_uv : TEXCOORD0; };

[shader("fragment")]
float4 fragmentMain(FSInput input) : SV_Target
{
    float2 uv = input.v_uv;
    float t = u_time * u_speed;

    float w1 = sin(uv.x * 4.5 + t + sin(uv.y * 3.0 - t * 0.6));
    float w2 = cos(uv.y * 3.8 - t * 0.8 + sin(uv.x * 5.0 + t * 0.5));
    float2 warp = float2(w1, w2) * u_refract;

    float4 tex = u_input_tex.Sample(clamp(uv + warp, float2(0.0, 0.0), float2(1.0, 1.0)));

    float band = 0.5 + 0.5 * sin(uv.x * 3.0 + w1 * 1.4 + uv.y * 2.5 - t * 0.5);
    float3 aurora = lerp(u_col1, u_col2, band);
    float ribbon = smoothstep(0.25, 0.95, 0.5 + 0.5 * sin(uv.y * 5.0 + w1 * 1.8));

    float3 screenCol = 1.0 - (1.0 - tex.rgb) * (1.0 - aurora * ribbon * u_mix);
    return float4(saturate(screenCol), tex.a);
}
