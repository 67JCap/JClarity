// Pure Shadertoy-style code: no uniform declarations at all.
void mainImage(out vec4 fragColor, in vec2 fragCoord)
{
    vec2 uv = fragCoord / iResolution.xy;
    vec3 col = 0.5 + 0.5 * cos(iTime + uv.xyx + vec3(0, 2, 4));
    vec3 src = texture(iChannel0, uv).rgb;
    float m = iMouse.z > 0.0 ? 1.0 : 0.0;
    fragColor = vec4(mix(col, src, 0.5 + 0.1 * m + 0.0 * float(iFrame)), 1.0);
}
