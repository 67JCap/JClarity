"""Руководство по написанию шейдеров для JClarity (ресурс MCP, инструмент и документация для ИИ-агентов)."""

AUTHORING_GUIDE = r'''# JClarity shader authoring guide

JClarity applies a **chain of full-screen fragment-shader passes** to an image or video frame.
Every shader is compiled by **Slang** (`slangc`) and the resulting GLSL runs both in the browser (WebGL2)
and on the server (OpenGL 3.3 via ModernGL) — the two renderers give the same picture.

## Languages
| Extension | Language | Notes |
|---|---|---|
| `.slang` | Slang (HLSL-like) — **preferred** | entry point is the function marked `[shader("fragment")]` |
| `.glsl`  | GLSL, compiled through Slang | `#version` and `precision` lines are optional; legacy `varying`/`gl_FragColor`/`texture2D` is auto-upgraded |
| `.glsl` with `mainImage` | Shadertoy style | no `main()` needed; `iTime iResolution iMouse iFrame iChannel0 iChannel1` are provided |

## Built-in inputs (set by JClarity — never shown as UI parameters)
| Name | Slang type | GLSL type | Meaning |
|---|---|---|---|
| `u_input_tex`  | `Sampler2D` | `sampler2D` | output of the previous pass (first pass: the source frame) |
| `u_source_tex` | `Sampler2D` | `sampler2D` | the original source frame (before any pass) |
| `u_time`       | `float`  | `float` | media time in seconds |
| `u_frame`      | `int`    | `int`   | frame index |
| `u_resolution` | `float2` | `vec2`  | frame size in pixels |
| `u_mouse`      | `float4` | `vec4`  | mouse xy (pixels, preview only; zeros in exports), zw = last click |

Declare only what you use. Use the exact names above.

## Coordinates
* The single fragment input is `float2 v_uv : TEXCOORD0` (GLSL: `in vec2 v_uv;`). **(0,0) is the bottom-left corner**, (1,1) the top-right.
  `SV_Position` / `gl_FragCoord` also have the origin at the bottom-left, in pixels.
* Exactly **one** `float4` colour output (`SV_Target`). One `float2` varying only.

## Parameters (sliders in the UI)
Any other `uniform` becomes a parameter. Describe it with a comment annotation anywhere in the file:

    // @param u_strength float default=0.8 min=0.0 max=2.0 step=0.05 label="Strength"
    // @param u_tint color default=[1.0,0.9,0.8] label="Tint"      (float3/float4 → colour picker)
    // @param u_invert bool default=false
    // @param u_radius int default=3 min=1 max=16 step=1
    // @param u_offset vec2 default=[0.0,0.0] min=-1 max=1

Types: `float int bool vec2 vec3 vec4 color`. Parameters that are not provided in a pipeline use `default`.
Without an annotation a uniform gets range 0..1 and default 0 — **always annotate** and give a sensible default
(a default of 0 on a gain/intensity parameter would produce a black image).

## Minimal Slang shader
```slang
// Brightness
// @param u_gain float default=1.0 min=0.0 max=3.0 step=0.01 label="Gain"
uniform Sampler2D u_input_tex;
uniform float u_gain;
struct FSInput { float2 v_uv : TEXCOORD0; };
[shader("fragment")]
float4 fragmentMain(FSInput input) : SV_Target
{
    float4 c = u_input_tex.Sample(input.v_uv);
    return float4(c.rgb * u_gain, c.a);
}
```

## Minimal GLSL shader
```glsl
// @param u_gain float default=1.0 min=0.0 max=3.0 step=0.01 label="Gain"
uniform sampler2D u_input_tex;
uniform float u_gain;
in vec2 v_uv;
out vec4 fragColor;
void main() { vec4 c = texture(u_input_tex, v_uv); fragColor = vec4(c.rgb * u_gain, c.a); }
```

## Reusable code
`#include "lib/common.slang"` pulls functions from `shaders/lib/` (`luma3`, `saturateColor`, `hash12`, …).

## Limitations
* No `half`/`double`, no compute/geometry/tessellation stages, no extra render targets.
* Separate `Texture2D` + `SamplerState` are merged automatically; prefer `Sampler2D`.
* `float3x3` uniforms are accepted by the compiler but cannot be set from the UI/JSON.
* A shader that ignores `u_input_tex` (generator) is fine.

## Recommended agent workflow
1. `inspect_capabilities` — check that Slang/FFmpeg/GPU are available.
2. `compile_shader` with your source → fix every `error` diagnostic (line/column are 1-based and point into *your* source).
3. `preview_shader` (or `render_preview` for several passes) — **look at the returned image**; use `compare=true` for before | after.
4. Iterate until it looks right, then `save_shader` (hot-reloads any open browser tab).
5. `run_pipeline` to export (image / video / GIF / ProRes / WebM / PNG sequence …); `list_export_formats` shows what is available.

## Pipeline JSON
```json
{
  "name": "demo",
  "input":  {"kind": "auto", "path": "photo.jpg"},
  "passes": [{"id": "p1", "shader_name": "film_grade.slang", "params": {"u_contrast": 1.2}}],
  "export": {"format": "png", "output_name": "result"}
}
```
`input.kind`: `auto` (detect by content) | `image` | `video` | `procedural` (built-in test card).
A pass may carry an inline `source` (+ `language`) instead of `shader_name`.

## Timeline: layers and clips
For several media files use a **timeline** instead of `input`: `layers` (bottom → top) and `clips`.
Every clip has its **own** shader chain (`clips[].passes`); the pipeline-level `passes` become a **master chain**
applied once to the composite of all layers.

```json
{
  "name": "demo_timeline",
  "layers": [
    {"id": "base",  "name": "V1"},
    {"id": "title", "name": "V2", "opacity": 0.8, "blend": "screen"}
  ],
  "clips": [
    {"id": "a", "name": "Intro", "layer": "base", "offset_sec": 0,
     "input": {"kind": "video", "path": "a.mp4", "start_sec": 2.0, "end_sec": 7.0},
     "passes": [{"id": "g", "shader_name": "film_grade.slang"}]},
    {"id": "b", "name": "Main",  "layer": "base",
     "input": {"kind": "video", "path": "b.mp4"}},
    {"id": "t", "name": "Glow",  "layer": "title", "offset_sec": 1.0,
     "input": {"kind": "procedural", "duration_sec": 3},
     "passes": [{"id": "x", "shader_name": "plasma_overlay.glsl"}]}
  ],
  "passes": [{"id": "m", "shader_name": "bloom_glow.slang"}],
  "export": {"format": "mp4", "output_name": "demo", "timeline_mode": "joined"}
}
```
* A clip is a **range of a source**: video → `input.start_sec`/`end_sec`; photo or test card → `input.duration_sec`.
* Position: `offset_sec` on the timeline. Omit it and the clip follows the previous clip **of the same layer**.
  Clips of one layer must not overlap (`validate_pipeline` says which ones do); clips of different layers overlap = composite.
* Layer: `visible` (hidden → not exported), `muted` (no sound, picture stays), `opacity` 0–1, `blend` normal|add|screen|multiply.
  A clip with `enabled: false` stays on the timeline but is skipped.
* The output size/fps come from the **earliest clip** (or `export.width/height/fps`); other clips are letterboxed. Gaps are transparent
  (flattened onto `export.background` for formats without alpha). Sound of all unmuted layers is mixed.
* `export.timeline_mode`: `joined` (default) — one file; `separate` — one file per clip (own chain + master chain, no compositing).
  Image formats: `joined` exports the frame at `export.frame_at_sec`, `separate` the first frame of every clip.
* **Cutting**: `split_clip` cuts clip(s) at a timeline position and returns the edited pipeline; `inspect_timeline` shows where every clip is.
  `render_preview` composites the frame at `time_sec` (or one clip with `clip`).
* Classic pipelines (`input` + `passes`, no `clips`) keep working: it is a one-clip timeline whose chain is `passes`.
'''
