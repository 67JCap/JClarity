// Рельеф / тиснение (GLSL): объёмное выдавливание по градиенту
// @param u_strength float default=2.0 min=0.2 max=6.0 step=0.1 label="Глубина рельефа"
// @param u_mix float default=0.85 min=0.0 max=1.0 step=0.05 label="Сила эффекта"
uniform sampler2D u_input_tex;
uniform vec2 u_resolution;
uniform float u_strength;
uniform float u_mix;

in vec2 v_uv;
out vec4 fragColor;

void main() {
    vec2 px = 1.0 / u_resolution;
    vec4 base = texture(u_input_tex, v_uv);
    vec3 tl = texture(u_input_tex, v_uv - px).rgb;
    vec3 br = texture(u_input_tex, v_uv + px).rgb;
    float diff = dot(br - tl, vec3(0.299, 0.587, 0.114)) * u_strength;
    vec3 relief = clamp(vec3(0.5) + vec3(diff), 0.0, 1.0);
    fragColor = vec4(mix(base.rgb, relief, u_mix), base.a);
}
