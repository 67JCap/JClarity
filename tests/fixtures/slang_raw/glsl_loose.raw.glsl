#version 450
layout(row_major) uniform;
layout(row_major) buffer;
layout(binding = 1)
uniform sampler2D u_input_tex_0;

struct GlobalParams_0
{
    float u_time_0;
    vec2 u_resolution_0;
    float u_amount_0;
};

layout(location = 0)
in vec2 v_uv_0;

vec4 _S1;

layout(binding = 0)
layout(std140) uniform block_GlobalParams_0
{
    float u_time_0;
    vec2 u_resolution_0;
    float u_amount_0;
}globalParams_0;
layout(location = 0)
out vec4 entryPointParam_main_fragColor_0;

void main()
{
    vec4 _S2 = (texture((u_input_tex_0), (v_uv_0)));
    vec3 _S3 = _S2.xyz;
    vec4 _S4 = vec4(mix(_S3, vec3(dot(_S3, vec3(0.29899999499320984, 0.58700001239776611, 0.11400000005960464))), globalParams_0.u_amount_0), _S2.w);
    _S1 = _S4;
    entryPointParam_main_fragColor_0 = _S4;
    return;
}

