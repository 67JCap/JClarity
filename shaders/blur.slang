// Размытие по Гауссу (5×5, радиус регулируется)
// @param u_radius float default=2.0 min=0.0 max=12.0 step=0.1 label="Радиус, px"
uniform Sampler2D u_input_tex;
uniform float2 u_resolution;
uniform float u_radius;

struct FSInput { float2 v_uv : TEXCOORD0; };

static const float kW[5] = { 0.0625, 0.25, 0.375, 0.25, 0.0625 };

[shader("fragment")]
float4 fragmentMain(FSInput input) : SV_Target
{
    float2 px = u_radius / u_resolution;
    float4 acc = float4(0, 0, 0, 0);
    for (int j = -2; j <= 2; j++)
        for (int i = -2; i <= 2; i++)
            acc += u_input_tex.Sample(input.v_uv + float2(i, j) * px) * (kW[i + 2] * kW[j + 2]);
    return acc;
}
