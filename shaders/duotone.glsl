// Дуотон (GLSL, компилируется через Slang): яркость → градиент между двумя цветами
// @param u_shadow color default=[0.05,0.02,0.20] label="Цвет теней"
// @param u_light color default=[1.0,0.80,0.45] label="Цвет светов"
// @param u_mix float default=1.0 min=0.0 max=1.0 step=0.01 label="Сила"

uniform sampler2D u_input_tex;
uniform vec3 u_shadow;
uniform vec3 u_light;
uniform float u_mix;

in vec2 v_uv;
out vec4 fragColor;

void main() {
    vec4 c = texture(u_input_tex, v_uv);
    float l = dot(c.rgb, vec3(0.2126, 0.7152, 0.0722));
    vec3 duo = mix(u_shadow, u_light, smoothstep(0.0, 1.0, l));
    fragColor = vec4(mix(c.rgb, duo, u_mix), c.a);
}
