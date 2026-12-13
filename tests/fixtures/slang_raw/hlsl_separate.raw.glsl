#version 450
layout(row_major) uniform;
layout(row_major) buffer;
layout(binding = 0)
uniform texture2D u_input_tex_0;

layout(binding = 1)
uniform sampler u_sampler_0;

layout(location = 0)
out vec4 entryPointParam_fragmentMain_0;

layout(location = 0)
in vec2 input_v_uv_0;

void main()
{
    entryPointParam_fragmentMain_0 = (texture(sampler2D(u_input_tex_0,u_sampler_0), (input_v_uv_0))) * vec4(1.0, 0.89999997615814209, 0.80000001192092896, 1.0);
    return;
}

