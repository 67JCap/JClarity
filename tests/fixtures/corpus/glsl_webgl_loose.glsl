#version 330
uniform sampler2D u_input_tex;
uniform float u_time;
uniform vec2 u_resolution;
uniform float u_amount;
in vec2 v_uv;
out vec4 fragColor;
void main() {
    vec4 c = texture(u_input_tex, v_uv);
    float g = dot(c.rgb, vec3(0.299, 0.587, 0.114));
    fragColor = vec4(mix(c.rgb, vec3(g), u_amount), c.a);
}
