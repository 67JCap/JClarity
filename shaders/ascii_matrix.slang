// Матричный терминал (Matrix / Digital Grid): пиксельная сетка с цифровым свечением
// @param u_cell float default=10.0 min=4.0 max=28.0 step=1.0 label="Размер ячейки, px"
// @param u_tint color default=[0.18,1.0,0.42] label="Цвет терминала"
// @param u_color_mix float default=0.15 min=0.0 max=1.0 step=0.05 label="Исходный цвет"
#include "lib/common.slang"

uniform Sampler2D u_input_tex;
uniform float u_time;
uniform float2 u_resolution;
uniform float u_cell;
uniform float3 u_tint;
uniform float u_color_mix;

struct FSInput { float2 v_uv : TEXCOORD0; };

[shader("fragment")]
float4 fragmentMain(FSInput input) : SV_Target
{
    float2 grid = max(u_resolution / max(u_cell, 3.0), float2(4.0, 4.0));
    float2 cellId = floor(input.v_uv * grid);
    float2 cellUv = frac(input.v_uv * grid);
    float4 sampleCol = u_input_tex.Sample((cellId + 0.5) / grid);
    float l = luma3(sampleCol.rgb);

    float rain = frac(hash12(float2(cellId.x, 1.0)) + u_time * (0.3 + 0.4 * hash12(float2(cellId.x, 7.0))) + cellId.y * 0.03);
    float rainBoost = 0.75 + 0.45 * smoothstep(0.75, 1.0, rain);

    float2 d = abs(cellUv - 0.5);
    float glyph = step(max(d.x, d.y), 0.16 + 0.28 * l);
    float3 mono = u_tint * l * rainBoost * glyph * 1.4;
    float3 colored = sampleCol.rgb * glyph * rainBoost * 1.3;
    return float4(saturate(lerp(mono, colored, u_color_mix)), sampleCol.a);
}
