#version 450
#extension GL_EXT_samplerless_texture_functions : require
layout(row_major) uniform;
layout(row_major) buffer;
layout(binding = 1)
uniform texture2D u_input_tex_0;

layout(binding = 2)
uniform sampler u_sampler_0;

struct SLANG_ParameterGroup_Extra_0
{
    float u_extra_0;
    int u_count_0;
};

layout(binding = 3)
layout(std140) uniform block_SLANG_ParameterGroup_Extra_0
{
    float u_extra_0;
    int u_count_0;
}Extra_0;
struct GlobalParams_0
{
    bool u_flag_0;
    vec4  u_palette_0[4];
    mat3x3 u_mat_0;
};

layout(binding = 0)
layout(std140) uniform block_GlobalParams_0
{
    bool u_flag_0;
    vec4  u_palette_0[4];
    mat3x3 u_mat_0;
}globalParams_0;
layout(location = 0)
out vec4 entryPointParam_fragmentMain_0;

layout(location = 0)
in vec2 input_v_uv_0;

void main()
{
    uint w_0;
    uint h_0;
    ((w_0) = textureSize((u_input_tex_0), 0).x), ((h_0) = textureSize((u_input_tex_0), 0).y);
    vec4 a_0 = (texture(sampler2D(u_input_tex_0,u_sampler_0), (input_v_uv_0)));
    ivec2 _S1 = ivec2(gl_FragCoord.xy) % ivec2(int(w_0), int(h_0));
    ivec3 _S2 = ivec3(_S1, 0);
    vec4 b_0 = (texelFetch((u_input_tex_0), ((_S2)).xy, ((_S2)).z));
    if((a_0.w) < 0.0010000000474974513)
    {
        discard;
    }
    vec3 m_0 = (((a_0.xyz) * (globalParams_0.u_mat_0)));
    vec4 c_0;
    if(globalParams_0.u_flag_0)
    {
        c_0 = globalParams_0.u_palette_0[(Extra_0.u_count_0) & 3];
    }
    else
    {
        c_0 = vec4(m_0, 1.0);
    }
    entryPointParam_fragmentMain_0 = (a_0 + b_0) * 0.5 * c_0 * Extra_0.u_extra_0 + dFdx(a_0.x);
    return;
}

