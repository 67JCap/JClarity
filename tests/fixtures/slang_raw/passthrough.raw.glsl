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
    float u_gain_0;
};

layout(binding = 0)
layout(std140) uniform block_GlobalParams_0
{
    float u_time_0;
    vec2 u_resolution_0;
    vec4 u_mouse_0;
    int u_frame_0;
    float u_gain_0;
}globalParams_0;
layout(location = 0)
out vec4 entryPointParam_fragmentMain_0;

layout(location = 0)
in vec2 input_v_uv_0;

void main()
{
    vec4 color_0 = (texture((u_input_tex_0), (input_v_uv_0)));
    entryPointParam_fragmentMain_0 = vec4(color_0.xyz * globalParams_0.u_gain_0, color_0.w);
    return;
}

