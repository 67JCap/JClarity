// Обрезка кадра (Crop): обрезка краёв с масштабированием или рамкой
// @param u_left float default=0.05 min=0.0 max=0.45 step=0.01 label="Слева"
// @param u_right float default=0.05 min=0.0 max=0.45 step=0.01 label="Справа"
// @param u_top float default=0.05 min=0.0 max=0.45 step=0.01 label="Сверху"
// @param u_bottom float default=0.05 min=0.0 max=0.45 step=0.01 label="Снизу"
// @param u_zoom_fit bool default=true label="Заполнить кадр"
uniform Sampler2D u_input_tex;
uniform float u_left;
uniform float u_right;
uniform float u_top;
uniform float u_bottom;
uniform bool u_zoom_fit;

struct FSInput { float2 v_uv : TEXCOORD0; };

[shader("fragment")]
float4 fragmentMain(FSInput input) : SV_Target
{
    float x0 = min(u_left, 0.48);
    float x1 = max(1.0 - u_right, x0 + 0.02);
    float y0 = min(u_bottom, 0.48);
    float y1 = max(1.0 - u_top, y0 + 0.02);

    if (u_zoom_fit)
    {
        float2 uv = float2(lerp(x0, x1, input.v_uv.x), lerp(y0, y1, input.v_uv.y));
        return u_input_tex.Sample(uv);
    }

    float2 uv = input.v_uv;
    if (uv.x < x0 || uv.x > x1 || uv.y < y0 || uv.y > y1)
        return float4(0.0, 0.0, 0.0, 1.0);
    return u_input_tex.Sample(uv);
}
