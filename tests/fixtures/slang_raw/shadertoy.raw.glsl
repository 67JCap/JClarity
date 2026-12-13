#version 450
layout(row_major) uniform;
layout(row_major) buffer;
layout(binding = 1)
uniform sampler2D u_input_tex_0;

struct GlobalParams_0
{
    float u_time_0;
    vec2 u_resolution_0;
    vec4 u_mouse_0;
    int u_frame_0;
};

layout(location = 0)
in vec2 v_uv_0;

vec4 _S1;

layout(binding = 0)
layout(std140) uniform block_GlobalParams_0
{
    float u_time_0;
    vec2 u_resolution_0;
    vec4 u_mouse_0;
    int u_frame_0;
}globalParams_0;
void mainImage_0(out vec4 fragColor_0, vec2 fragCoord_0)
{
    vec2 uv_0 = fragCoord_0 / vec3(globalParams_0.u_resolution_0, 1.0).xy;
    vec3 col_0 = 0.5 + 0.5 * cos(globalParams_0.u_time_0 + uv_0.xyx + vec3(0.0, 2.0, 4.0));
    vec3 src_0 = (texture((u_input_tex_0), (uv_0))).xyz;
    float m_0;
    if((globalParams_0.u_mouse_0.z) > 0.0)
    {
        m_0 = 1.0;
    }
    else
    {
        m_0 = 0.0;
    }
    fragColor_0 = vec4(mix(col_0, src_0, 0.5 + 0.10000000149011612 * m_0 + 0.0 * float(globalParams_0.u_frame_0)), 1.0);
    return;
}

layout(location = 0)
out vec4 entryPointParam_main_o_shadertoy_color_0;

void main()
{
    mainImage_0(_S1, v_uv_0 * globalParams_0.u_resolution_0);
    entryPointParam_main_o_shadertoy_color_0 = _S1;
    return;
}

