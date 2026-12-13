// Дышащий космос: мягкие гармоничные волны масштаба и сдвига фаз от центра
// @param u_amp float default=0.022 min=0.0 max=0.08 step=0.002 label="Глубина дыхания"
// @param u_rings float default=8.0 min=2.0 max=24.0 step=0.5 label="Число волн"
// @param u_speed float default=1.4 min=0.0 max=5.0 step=0.1 label="Ритм"
// @param u_chroma float default=0.006 min=0.0 max=0.025 step=0.001 label="Мягкая призма"
uniform Sampler2D u_input_tex;
uniform float u_time;
uniform float2 u_resolution;
uniform float u_amp;
uniform float u_rings;
uniform float u_speed;
uniform float u_chroma;

struct FSInput { float2 v_uv : TEXCOORD0; };

[shader("fragment")]
float4 fragmentMain(FSInput input) : SV_Target
{
    float aspect = u_resolution.x / max(u_resolution.y, 1.0);
    float2 dir = input.v_uv - 0.5;
    float r = length(dir * float2(aspect, 1.0));
    float wave = sin(r * u_rings - u_time * u_speed) * exp(-r * 1.4);

    float2 nDir = r > 0.0001 ? dir / r : float2(0.0, 0.0);
    float2 uvBase = input.v_uv + nDir * wave * u_amp;
    float2 cOff = nDir * (u_chroma * (0.3 + abs(wave)));

    float cr = u_input_tex.Sample(clamp(uvBase + cOff, float2(0.0, 0.0), float2(1.0, 1.0))).r;
    float cg = u_input_tex.Sample(clamp(uvBase, float2(0.0, 0.0), float2(1.0, 1.0))).g;
    float cb = u_input_tex.Sample(clamp(uvBase - cOff, float2(0.0, 0.0), float2(1.0, 1.0))).b;
    float ca = u_input_tex.Sample(clamp(uvBase, float2(0.0, 0.0), float2(1.0, 1.0))).a;

    return float4(cr, cg, cb, ca);
}
