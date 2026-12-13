precision mediump float;
varying vec2 v_uv;
uniform sampler2D u_input_tex;
uniform float u_time;
void main() {
  vec4 c = texture2D(u_input_tex, v_uv);
  gl_FragColor = vec4(c.rgb * (0.5 + 0.5*sin(u_time)), 1.0);
}
