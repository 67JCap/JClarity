#version 450
layout(row_major) uniform;
layout(row_major) buffer;
layout(binding = 1)
uniform sampler2D u_input_tex_0;

struct Params_0
{
    float a_0;
    vec3 b_0;
};

struct GlobalParams_0
{
    vec2 u_resolution_0;
    int u_radius_0;
    float u_sharp_0;
    vec3 u_tint_0;
    bool u_enabled_0;
    vec2 u_offset_0;
    Params_0 u_params_0;
};

layout(binding = 0)
layout(std140) uniform block_GlobalParams_0
{
    vec2 u_resolution_0;
    int u_radius_0;
    float u_sharp_0;
    vec3 u_tint_0;
    bool u_enabled_0;
    vec2 u_offset_0;
    Params_0 u_params_0;
}globalParams_0;
const float  kWeights_0[5] = float[](0.0625, 0.25, 0.375, 0.25, 0.0625);
vec4 blur_0(vec2 uv_0, vec2 px_0)
{
    const vec4 _S1 = vec4(0.0, 0.0, 0.0, 0.0);
    int i_0 = -2;
    vec4 acc_0 = _S1;
    for(;;)
    {
        if(i_0 <= 2)
        {
        }
        else
        {
            break;
        }
        int j_0 = -2;
        for(;;)
        {
            if(j_0 <= 2)
            {
            }
            else
            {
                break;
            }
            vec4 acc_1 = acc_0 + (texture((u_input_tex_0), (uv_0 + vec2(float(i_0), float(j_0)) * px_0 * float(globalParams_0.u_radius_0)))) * kWeights_0[i_0 + 2] * kWeights_0[j_0 + 2];
            j_0 = j_0 + 1;
            acc_0 = acc_1;
        }
        i_0 = i_0 + 1;
    }
    return acc_0;
}

uint hashu_0(uint x_0)
{
    uint _S2 = (x_0 ^ (x_0 >> 16)) * 2146121005U;
    return _S2 ^ (_S2 >> 15);
}

layout(location = 0)
out vec4 entryPointParam_fragmentMain_0;

layout(location = 0)
in vec2 input_v_uv_0;

void main()
{
    vec4 c_0 = (texture((u_input_tex_0), (input_v_uv_0 + globalParams_0.u_offset_0)));
    vec4 b_1 = blur_0(input_v_uv_0, 1.0 / globalParams_0.u_resolution_0);
    float h_0 = float(hashu_0(uint(input_v_uv_0.x * 1000.0) ^ uint(input_v_uv_0.y * 777.0))) / 4.294967296e+09;
    vec4 o_0;
    if(globalParams_0.u_enabled_0)
    {
        o_0 = c_0 + (c_0 - b_1) * globalParams_0.u_sharp_0;
    }
    else
    {
        o_0 = c_0;
    }
    entryPointParam_fragmentMain_0 = vec4(o_0.xyz * globalParams_0.u_tint_0 * globalParams_0.u_params_0.b_0 + h_0 * 0.0010000000474974513 * globalParams_0.u_params_0.a_0, o_0.w);
    return;
}

