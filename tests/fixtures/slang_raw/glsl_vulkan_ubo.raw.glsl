#version 450
layout(row_major) uniform;
layout(row_major) buffer;
layout(binding = 0)
uniform sampler2D u_input_tex_0;

struct SLANG_ParameterGroup_Params_0
{
    float u_time_0;
    float u_amount_0;
};

layout(binding = 1)
layout(std140) uniform block_SLANG_ParameterGroup_Params_0
{
    float u_time_0;
    float u_amount_0;
}Params_0;
vec4 _S1;

layout(location = 0)
out vec4 entryPointParam_main_fragColor_0;

layout(location = 0)
in vec2 v_uv_0;

void main()
{
    vec4 _S2 = (texture((u_input_tex_0), (v_uv_0))) * (1.0 + 0.10000000149011612 * sin(Params_0.u_time_0)) * Params_0.u_amount_0;
    _S1 = _S2;
    entryPointParam_main_fragColor_0 = _S2;
    return;
}

