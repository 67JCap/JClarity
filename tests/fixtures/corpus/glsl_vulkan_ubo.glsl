#version 450
layout(binding = 0) uniform sampler2D u_input_tex;
layout(location = 0) in vec2 v_uv;
layout(location = 0) out vec4 fragColor;
layout(std140, binding = 1) uniform Params { float u_time; float u_amount; };
void main() { fragColor = texture(u_input_tex, v_uv) * (1.0 + 0.1*sin(u_time)) * u_amount; }
