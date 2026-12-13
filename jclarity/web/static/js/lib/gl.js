// WebGL2-рендерер предпросмотра (общий для студии и песочницы).
//
// Конвейер кадра:  источник → [проход 1] → [проход 2] → … → «результат» → display-проход → canvas
//
// • Пользовательские шейдеры рендерятся в RGBA8-текстуры (FBO) — как на сервере (ModernGL).
// • Финальный display-проход рисует результат/оригинал/сравнение/разницу/альфу/сетку UV.
//   Он ВСЕГДА выводит хотя бы оригинал, поэтому «чёрного экрана» при ошибке шейдера не бывает.
// • Ориентация: UNPACK_FLIP_Y → v_uv (0,0) = левый нижний угол, как на сервере.

/** ДОЛЖЕН совпадать с jclarity.compiler.glsl_adapter.WEBGL2_VERTEX (проверяется тестом). */
export const VERTEX_SRC = `#version 300 es
in vec2 a_pos;
out vec2 v_uv;
void main() {
    v_uv = a_pos * 0.5 + 0.5;
    gl_Position = vec4(a_pos, 0.0, 1.0);
}
`;

const DISPLAY_FRAG = `#version 300 es
precision highp float;
precision highp int;
uniform sampler2D u_result;
uniform sampler2D u_source;
uniform int u_mode;        // 0 результат, 1 оригинал, 2 сравнение, 3 разница, 4 альфа, 5 сетка UV
uniform float u_split;
uniform float u_diff_gain;
uniform vec2 u_size;
in vec2 v_uv;
out vec4 o_color;

vec3 checker(vec2 px) {
    vec2 c = floor(px / 12.0);
    return mix(vec3(0.16), vec3(0.25), mod(c.x + c.y, 2.0));
}
vec4 over(vec4 c, vec2 px) { return vec4(mix(checker(px), c.rgb, c.a), 1.0); }

void main() {
    vec4 res = texture(u_result, v_uv);
    vec4 src = texture(u_source, v_uv);
    vec4 col = over(res, gl_FragCoord.xy);
    if (u_mode == 1) {
        col = over(src, gl_FragCoord.xy);
    } else if (u_mode == 2) {
        col = v_uv.x < u_split ? over(src, gl_FragCoord.xy) : over(res, gl_FragCoord.xy);
        float d = abs(v_uv.x - u_split) * u_size.x;
        col.rgb = mix(col.rgb, vec3(1.0), 1.0 - smoothstep(0.8, 1.8, d));
    } else if (u_mode == 3) {
        col = vec4(clamp(abs(res.rgb - src.rgb) * u_diff_gain, 0.0, 1.0), 1.0);
    } else if (u_mode == 4) {
        col = vec4(vec3(res.a), 1.0);
    } else if (u_mode == 5) {
        vec2 g = v_uv * 10.0;
        vec2 f = abs(fract(g - 0.5) - 0.5) / max(fwidth(g), vec2(1e-4));
        float minor = 1.0 - min(min(f.x, f.y), 1.0);
        vec2 ax = abs(v_uv - 0.5) * u_size;
        col.rgb = mix(col.rgb, vec3(1.0), minor * 0.28);
        col.rgb = mix(col.rgb, vec3(1.0, 0.3, 0.3), 1.0 - smoothstep(0.5, 1.6, ax.x));
        col.rgb = mix(col.rgb, vec3(0.3, 1.0, 0.4), 1.0 - smoothstep(0.5, 1.6, ax.y));
        vec2 px = gl_FragCoord.xy;
        if (px.y < 4.0 && px.x < 90.0) col.rgb = vec3(1.0, 0.3, 0.3);     // U → (по горизонтали)
        if (px.x < 4.0 && px.y < 90.0) col.rgb = vec3(0.3, 1.0, 0.4);     // V ↑ (по вертикали)
        if (px.x < 12.0 && px.y < 12.0) col.rgb = vec3(1.0, 0.9, 0.2);    // начало координат (0,0)
    }
    o_color = col;
}
`;

const BLIT_FRAG = `#version 300 es
precision highp float;
uniform sampler2D u_input_tex;
in vec2 v_uv;
out vec4 o_color;
void main() { o_color = texture(u_input_tex, v_uv); }
`;

// Режим слоёв (таймлайн). Подгонка кадра клипа к холсту: «вписать» с чёрными полями, как на сервере (contain).
const FIT_FRAG = `#version 300 es
precision highp float;
uniform sampler2D u_tex;
uniform vec4 u_rect;       // xy — центр клипа в UV, zw — размер клипа в долях холста
uniform vec2 u_canvas_size;
uniform vec2 u_rot;        // (cos(rad), sin(rad)) по часовой стрелке на экране
uniform float u_bg_alpha;
in vec2 v_uv;
out vec4 o_color;
void main() {
    vec2 d_px = (v_uv - u_rect.xy) * u_canvas_size;
    vec2 local_px = vec2(
        d_px.x * u_rot.x - d_px.y * u_rot.y,
        d_px.x * u_rot.y + d_px.y * u_rot.x
    );
    vec2 clip_px = max(vec2(1.0), u_rect.zw * u_canvas_size);
    vec2 uv = local_px / clip_px + 0.5;
    if (uv.x < 0.0 || uv.x > 1.0 || uv.y < 0.0 || uv.y > 1.0) { o_color = vec4(0.0, 0.0, 0.0, u_bg_alpha); return; }
    o_color = texture(u_tex, uv);
}
`;

// Наложение слоя: Porter-Duff «over» с режимом смешивания по W3C Compositing. ДОЛЖНО совпадать с jclarity/media/compositor.py.
const COMPOSITE_FRAG = `#version 300 es
precision highp float;
uniform sampler2D u_dst;
uniform sampler2D u_src;
uniform float u_opacity;
uniform int u_blend;       // 0 normal, 1 add, 2 screen, 3 multiply
uniform int u_has_dst;
in vec2 v_uv;
out vec4 o_color;
vec3 blendFn(vec3 cb, vec3 cs) {
    if (u_blend == 1) return min(cb + cs, vec3(1.0));
    if (u_blend == 2) return cb + cs - cb * cs;
    if (u_blend == 3) return cb * cs;
    return cs;
}
void main() {
    vec4 s = texture(u_src, v_uv);
    float sa = s.a * u_opacity;
    if (u_has_dst == 0) { o_color = vec4(s.rgb, sa); return; }
    vec4 d = texture(u_dst, v_uv);
    vec3 cs = s.rgb;
    if (u_blend != 0) cs = (1.0 - d.a) * cs + d.a * blendFn(d.rgb, cs);
    float oa = sa + d.a * (1.0 - sa);
    vec3 num = sa * cs + d.a * (1.0 - sa) * d.rgb;
    o_color = vec4(oa > 1e-6 ? num / oa : vec3(0.0), oa);
}
`;

export const BLEND_INDEX = { normal: 0, add: 1, screen: 2, multiply: 3 };
export const VIEW_MODES = { result: 0, source: 1, split: 2, diff: 3, alpha: 4, uv: 5 };

/** Разбор лога ANGLE/драйвера: «ERROR: 0:12: 'x' : message». */
export function parseGlLog(log) {
  const out = [];
  for (const raw of String(log || '').split('\n')) {
    const m = /^(ERROR|WARNING):\s*(\d+):(\d+):\s*(.*)$/.exec(raw.trim());
    if (m) out.push({ severity: m[1] === 'ERROR' ? 'error' : 'warning', line: parseInt(m[3], 10), message: m[4] });
    else if (raw.trim()) out.push({ severity: 'error', line: 0, message: raw.trim() });
  }
  return out;
}

const num = v => { const n = typeof v === 'boolean' ? (v ? 1 : 0) : Number(Array.isArray(v) ? v[0] : v); return Number.isFinite(n) ? n : 0; };
function flat(v) {
  if (Array.isArray(v)) return v.flatMap(flat);
  return [num(v)];
}
function vecN(v, n, count = 1) {
  const a = flat(v);
  const want = n * count;
  if (a.length === 1) a.fill(a[0], 1, want);
  while (a.length < want) a.push(n === 4 && a.length % 4 === 3 ? 1 : 0);
  return new Float32Array(a.slice(0, want));
}

export class GLPreview {
  /**
   * @param {HTMLCanvasElement} canvas
   * @param {{maxDim?: number, onStats?: Function, onInspect?: Function, onError?: Function}} opts
   */
  constructor(canvas, opts = {}) {
    this.canvas = canvas;
    this.opts = { maxDim: 2560, ...opts };
    this.programs = new Map();   // key → {prog, uniforms, compile, error, log}
    this.passes = [];            // [{id, key, enabled, params}]
    this.source = null;          // {type: 'image'|'video', el, width, height}
    this.viewMode = 'result';
    this.split = 0.5;
    this.diffGain = 4;
    this.mouse = [0, 0, 0, 0];
    this.inspectPoint = null;
    this.inspectValue = null;
    this.targets = [null, null];
    this.size = { w: 640, h: 360 };
    this._raf = 0;
    this._dirty = true;
    this._clock = { playing: true, base: 0, start: performance.now() };
    this._lastVideoTime = -1;
    this._forceUpload = true;
    this._snapshots = [];
    this._fpsFrames = 0;
    this._fpsT = performance.now();
    this.lastResultFbo = null;
    this.stats = { fps: 0, w: 0, h: 0, passes: 0 };
    this._comp = null;           // режим слоёв: {width, height, fps}; null — обычный режим с одним источником
    this._frame = null;          // кадр композиции: {layers, master, time, animated}
    this._layerTex = new Map();  // id клипа → {tex, src, uploaded, lastTime, force, used}
    this._compTargets = null;    // {base, acc:[a,b], raw:[a,b]} — рабочие цели композиции
    this._lastSweep = 0;
    this._initGL();
    canvas.addEventListener('webglcontextlost', e => { e.preventDefault(); this._lost = true; });
    canvas.addEventListener('webglcontextrestored', () => { this._lost = false; this._restore(); });
  }

  // ----------------------------------------------------------------------------- инициализация --
  static supported() {
    try { return !!document.createElement('canvas').getContext('webgl2'); } catch { return false; }
  }

  _initGL() {
    const gl = this.gl = this.canvas.getContext('webgl2', {
      alpha: false, antialias: false, depth: false, stencil: false, premultipliedAlpha: false,
      preserveDrawingBuffer: false, powerPreference: 'high-performance',
    });
    if (!gl) throw new Error('WebGL2 недоступен в этом браузере/на этом устройстве.');
    this.info = {
      vendor: gl.getParameter(gl.VENDOR), renderer: gl.getParameter(gl.RENDERER), version: gl.getParameter(gl.VERSION),
      maxTexture: gl.getParameter(gl.MAX_TEXTURE_SIZE),
    };
    // Полноэкранный прямоугольник
    const vbo = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, vbo);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
    this.vao = gl.createVertexArray();
    gl.bindVertexArray(this.vao);
    gl.enableVertexAttribArray(0);
    gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);

    this.display = this._build(DISPLAY_FRAG);
    this.blit = this._build(BLIT_FRAG);
    this.fit = this._build(FIT_FRAG);
    this.compositor = this._build(COMPOSITE_FRAG);
    if (!this.display.ok) throw new Error('Внутренняя ошибка display-шейдера: ' + this.display.log);
    if (!this.fit.ok || !this.compositor.ok) throw new Error('Внутренняя ошибка шейдеров слоёв: ' + (this.fit.log || this.compositor.log));

    // Пустая (серая) текстура-заглушка: гарантирует, что что-то нарисуется даже без источника.
    this.placeholder = this._makeTexture(2, 2, new Uint8Array([40, 44, 56, 255, 56, 60, 74, 255, 56, 60, 74, 255, 40, 44, 56, 255]));
    this.sourceTex = this._makeTexture(2, 2, null);
    this._srcUploaded = false;
    this._resizeTargets();
  }

  _restore() {
    const progs = [...this.programs.entries()].map(([k, v]) => [k, v.compile]);
    const src = this.source;
    const comp = this._comp;
    this.programs.clear();
    this._layerTex.clear();
    this._compTargets = null;
    this._initGL();
    for (const [k, c] of progs) if (c) this.setShader(k, c);
    if (src) this.setSource(src);
    if (comp) this.setComposition(comp);
    for (const rt of this._layerTex.values()) rt.force = true;
    this._dirty = true;
  }

  _makeTexture(w, h, data) {
    const gl = this.gl;
    const tex = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, w, h, 0, gl.RGBA, gl.UNSIGNED_BYTE, data);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    return tex;
  }

  _makeTarget(w, h) {
    const gl = this.gl;
    const tex = this._makeTexture(w, h, null);
    const fbo = gl.createFramebuffer();
    gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, tex, 0);
    const ok = gl.checkFramebufferStatus(gl.FRAMEBUFFER) === gl.FRAMEBUFFER_COMPLETE;
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    return { tex, fbo, ok, w, h };
  }

  _resizeTargets() {
    const gl = this.gl;
    const { w, h } = this.size;
    for (const t of this.targets) if (t) { gl.deleteTexture(t.tex); gl.deleteFramebuffer(t.fbo); }
    this.targets = [this._makeTarget(w, h), this._makeTarget(w, h)];
    if (this._srcFbo) { gl.deleteFramebuffer(this._srcFbo); this._srcFbo = null; }
    this._freeCompTargets();
    this.canvas.width = w;
    this.canvas.height = h;
  }

  _freeCompTargets() {
    const t = this._compTargets;
    if (!t) return;
    const gl = this.gl;
    for (const x of [t.base, ...t.acc, ...t.raw]) { gl.deleteTexture(x.tex); gl.deleteFramebuffer(x.fbo); }
    this._compTargets = null;
  }

  _ensureCompTargets() {
    if (this._compTargets) return this._compTargets;
    const { w, h } = this.size;
    this._compTargets = {
      base: this._makeTarget(w, h),
      acc: [this._makeTarget(w, h), this._makeTarget(w, h)],
      raw: [this._makeTarget(w, h), this._makeTarget(w, h)],
    };
    return this._compTargets;
  }

  // -------------------------------------------------------------------------------- шейдеры --
  _compileStage(type, src) {
    const gl = this.gl;
    const sh = gl.createShader(type);
    gl.shaderSource(sh, src);
    gl.compileShader(sh);
    const ok = gl.getShaderParameter(sh, gl.COMPILE_STATUS);
    const log = gl.getShaderInfoLog(sh) || '';
    return { sh, ok, log };
  }

  /** Собирает программу. Возвращает {ok, prog, uniforms, log, errors, stage}. Проверяются ОБЕ стадии. */
  _build(fragSrc, vertSrc = VERTEX_SRC) {
    const gl = this.gl;
    const vs = this._compileStage(gl.VERTEX_SHADER, vertSrc);
    const fs = this._compileStage(gl.FRAGMENT_SHADER, fragSrc);
    if (!vs.ok || !fs.ok) {
      const stage = !vs.ok ? 'vertex' : 'fragment';
      const log = !vs.ok ? vs.log : fs.log;
      gl.deleteShader(vs.sh); gl.deleteShader(fs.sh);
      return { ok: false, stage, log, errors: parseGlLog(log) };
    }
    const prog = gl.createProgram();
    gl.attachShader(prog, vs.sh);
    gl.attachShader(prog, fs.sh);
    gl.bindAttribLocation(prog, 0, 'a_pos');
    gl.linkProgram(prog);
    gl.deleteShader(vs.sh); gl.deleteShader(fs.sh);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
      const log = gl.getProgramInfoLog(prog) || 'Ошибка линковки';
      gl.deleteProgram(prog);
      return { ok: false, stage: 'link', log, errors: parseGlLog(log) };
    }
    return { ok: true, prog, uniforms: this._introspect(prog), log: '', errors: [] };
  }

  _introspect(prog) {
    const gl = this.gl;
    const map = new Map();
    const n = gl.getProgramParameter(prog, gl.ACTIVE_UNIFORMS);
    for (let i = 0; i < n; i++) {
      const info = gl.getActiveUniform(prog, i);
      if (!info) continue;
      const isArray = info.name.endsWith('[0]');
      const base = isArray ? info.name.slice(0, -3) : info.name;
      map.set(base, { loc: gl.getUniformLocation(prog, info.name), type: info.type, size: info.size, isArray });
    }
    return map;
  }

  /**
   * Подменяет программу для ключа. При ошибке предыдущая рабочая версия остаётся в строю
   * (как в Shadertoy), а описание ошибки возвращается вызывающему.
   */
  setShader(key, compileResult) {
    const entry = this.programs.get(key) || { prog: null, uniforms: new Map(), compile: null };
    if (!compileResult || !compileResult.success || !compileResult.webgl2_source) {
      entry.error = { stage: 'slang', errors: (compileResult?.diagnostics || []).filter(d => d.severity === 'error'), log: '' };
      this.programs.set(key, entry);
      this._dirty = true;
      return { ok: false, error: entry.error };
    }
    const built = this._build(compileResult.webgl2_source);
    if (!built.ok) {
      entry.error = { stage: built.stage, errors: built.errors, log: built.log };
      this.programs.set(key, entry);
      this._dirty = true;
      return { ok: false, error: entry.error };
    }
    if (entry.prog) this.gl.deleteProgram(entry.prog);
    entry.prog = built.prog;
    entry.uniforms = built.uniforms;
    entry.compile = compileResult;
    entry.error = null;
    this.programs.set(key, entry);
    this._dirty = true;
    return { ok: true, error: null };
  }

  removeShader(key) {
    const e = this.programs.get(key);
    if (e && e.prog) this.gl.deleteProgram(e.prog);
    this.programs.delete(key);
    this._dirty = true;
  }

  hasProgram(key) { const e = this.programs.get(key); return !!(e && e.prog); }

  setPasses(passes) { this.passes = passes; this._dirty = true; }
  markDirty() { this._dirty = true; }
  setViewMode(mode) { this.viewMode = mode in VIEW_MODES ? mode : 'result'; this._dirty = true; }
  setSplit(v) { this.split = Math.min(1, Math.max(0, v)); this._dirty = true; }

  // ------------------------------------------------------------------------------- источник --
  /** @param {{type:'image'|'video', el: HTMLImageElement|HTMLVideoElement, width:number, height:number}} src */
  setSource(src) {
    const gl = this.gl;
    this.source = src;
    const max = this.info.maxTexture;
    if (src.width > max || src.height > max) throw new Error(`Файл слишком большой для этой видеокарты (максимум ${max}px).`);
    this._computeSize();
    this._resizeTargets();
    gl.bindTexture(gl.TEXTURE_2D, this.sourceTex);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, src.width, src.height, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
    this._srcUploaded = false;
    this._forceUpload = true;
    this._lastVideoTime = -1;
    this.resetClock();
    this._dirty = true;
  }

  /** Рабочее разрешение: исходный размер, ограниченный maxDim по длинной стороне. */
  _computeSize() {
    const src = this.source;
    if (!src) return;
    const k = Math.min(1, this.opts.maxDim / Math.max(src.width, src.height));
    this.size = { w: Math.max(16, Math.round(src.width * k)), h: Math.max(16, Math.round(src.height * k)) };
    this.previewScale = k;
  }

  /** Меняет предел разрешения предпросмотра «на лету» (без сброса времени). */
  setMaxDim(d) {
    this.opts.maxDim = d;
    if (this.source) { this._computeSize(); this._resizeTargets(); this._dirty = true; }
  }

  clearSource() {
    this.source = null;
    this.size = { w: 640, h: 360 };
    this._resizeTargets();
    this._srcUploaded = false;
    this._dirty = true;
  }

  _uploadSource() {
    const src = this.source;
    if (!src) return;
    const gl = this.gl;
    if (src.type === 'video') {
      const v = src.el;
      if (v.readyState < 2) return;
      if (!this._forceUpload && v.currentTime === this._lastVideoTime) return;
      this._lastVideoTime = v.currentTime;
    } else if (this._srcUploaded && !this._forceUpload) {
      return;
    }
    gl.bindTexture(gl.TEXTURE_2D, this.sourceTex);
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true);
    gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false);
    gl.pixelStorei(gl.UNPACK_COLORSPACE_CONVERSION_WEBGL, gl.NONE);
    try {
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, gl.RGBA, gl.UNSIGNED_BYTE, src.el);
      this._srcUploaded = true;
      this._forceUpload = false;
      this._dirty = true;
    } catch (e) {
      if (this.opts.onError) this.opts.onError('source', e);
    }
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
  }

  /** Принудительно перезалить кадр (после seek). */
  invalidateSource() { this._forceUpload = true; this._dirty = true; }

  // ---------------------------------------------------------------------------------- время --
  resetClock() { this._clock = { playing: this._clock ? this._clock.playing : true, base: 0, start: performance.now() }; this._dirty = true; }
  get isVideo() { return !!this.source && this.source.type === 'video'; }
  get playing() { return this.isVideo ? !this.source.el.paused : this._clock.playing; }
  get time() {
    if (this.isVideo) return this.source.el.currentTime;
    return this._clock.playing ? this._clock.base + (performance.now() - this._clock.start) / 1000 : this._clock.base;
  }
  play() {
    if (this.isVideo) { this.source.el.play().catch(() => {}); return; }
    if (!this._clock.playing) { this._clock.playing = true; this._clock.start = performance.now(); }
  }
  pause() {
    if (this.isVideo) { this.source.el.pause(); return; }
    if (this._clock.playing) { this._clock.base = this.time; this._clock.playing = false; }
    this._dirty = true;
  }
  toggle() { this.playing ? this.pause() : this.play(); }
  seek(t) {
    if (this.isVideo) { this.source.el.currentTime = Math.max(0, t); this._forceUpload = true; }
    else { this._clock.base = Math.max(0, t); this._clock.start = performance.now(); }
    this._dirty = true;
  }

  // ---------------------------------------------------------------------------- указатель --
  /** x, y — в пикселях рабочего разрешения, начало слева-снизу. */
  setMouse(x, y, down = false, click = false) {
    this.mouse[0] = x; this.mouse[1] = y;
    if (click) { this.mouse[2] = x; this.mouse[3] = y; }
    if (!down && !click) { /* позиция клика сохраняется до следующего клика */ }
    this._dirty = true;
  }
  inspect(x, y) { this.inspectPoint = x === null ? null : { x: Math.floor(x), y: Math.floor(y) }; this._dirty = true; }

  // ---------------------------------------------------------------------------- uniforms --
  _setUniform(u, v) {
    const gl = this.gl;
    if (!u || u.loc === null || u.loc === undefined) return;
    const n = u.size || 1;
    switch (u.type) {
      case gl.FLOAT: u.isArray ? gl.uniform1fv(u.loc, vecN(v, 1, n)) : gl.uniform1f(u.loc, num(v)); break;
      case gl.FLOAT_VEC2: gl.uniform2fv(u.loc, vecN(v, 2, n)); break;
      case gl.FLOAT_VEC3: gl.uniform3fv(u.loc, vecN(v, 3, n)); break;
      case gl.FLOAT_VEC4: gl.uniform4fv(u.loc, vecN(v, 4, n)); break;
      case gl.INT: case gl.BOOL: u.isArray ? gl.uniform1iv(u.loc, Int32Array.from(vecN(v, 1, n))) : gl.uniform1i(u.loc, Math.round(num(v))); break;
      case gl.INT_VEC2: case gl.BOOL_VEC2: gl.uniform2iv(u.loc, Int32Array.from(vecN(v, 2, n))); break;
      case gl.INT_VEC3: case gl.BOOL_VEC3: gl.uniform3iv(u.loc, Int32Array.from(vecN(v, 3, n))); break;
      case gl.INT_VEC4: case gl.BOOL_VEC4: gl.uniform4iv(u.loc, Int32Array.from(vecN(v, 4, n))); break;
      case gl.UNSIGNED_INT: gl.uniform1ui(u.loc, Math.max(0, Math.round(num(v)))); break;
      case gl.FLOAT_MAT2: gl.uniformMatrix2fv(u.loc, false, vecN(v, 4, n)); break;
      case gl.FLOAT_MAT3: gl.uniformMatrix3fv(u.loc, false, vecN(v, 9, n)); break;
      case gl.FLOAT_MAT4: gl.uniformMatrix4fv(u.loc, false, vecN(v, 16, n)); break;
      default: break; // сэмплеры и прочее задаются отдельно
    }
  }

  /** ``originalTex`` — что видит шейдер как ``u_source_tex`` (по умолчанию исходный кадр; в режиме слоёв — кадр клипа или композиция). */
  _runPass(entry, params, srcTex, dst, time, frame, originalTex = this.sourceTex) {
    const gl = this.gl;
    const { w, h } = this.size;
    gl.bindFramebuffer(gl.FRAMEBUFFER, dst.fbo);
    gl.viewport(0, 0, w, h);
    gl.useProgram(entry.prog);
    gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, srcTex);
    gl.activeTexture(gl.TEXTURE1); gl.bindTexture(gl.TEXTURE_2D, originalTex);
    const U = entry.uniforms;
    const setI = (name, v) => { const u = U.get(name); if (u && u.loc) gl.uniform1i(u.loc, v); };
    setI('u_input_tex', 0);
    setI('u_source_tex', 1);
    let extra = 2;
    for (const [name, u] of U) {
      if (u.type === gl.SAMPLER_2D && name !== 'u_input_tex' && name !== 'u_source_tex') {
        gl.activeTexture(gl.TEXTURE0 + extra); gl.bindTexture(gl.TEXTURE_2D, this.placeholder);
        gl.uniform1i(u.loc, extra++);
      }
    }
    gl.activeTexture(gl.TEXTURE0);
    const t = U.get('u_time'); if (t) gl.uniform1f(t.loc, time);
    const f = U.get('u_frame'); if (f) gl.uniform1i(f.loc, frame);
    const r = U.get('u_resolution'); if (r) gl.uniform2f(r.loc, w, h);
    const m = U.get('u_mouse'); if (m) gl.uniform4f(m.loc, this.mouse[0], this.mouse[1], this.mouse[2], this.mouse[3]);
    for (const [name, value] of Object.entries(params || {})) {
      const u = U.get(name) || U.get(`${name}[0]`);
      if (u) this._setUniform(u, value);
    }
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
  }

  // --------------------------------------------------------------------------------- кадр --
  start() {
    if (this._raf) return;
    const loop = ts => { this._raf = requestAnimationFrame(loop); this.renderFrame(ts); };
    this._raf = requestAnimationFrame(loop);
  }
  stop() { cancelAnimationFrame(this._raf); this._raf = 0; }

  renderFrame() {
    if (this._lost) return;
    if (this.opts.onFrame) this.opts.onFrame(performance.now());
    if (this._comp) { this._renderComposition(); return; }
    const gl = this.gl;
    this._uploadSource();
    const animated = this.playing || this._snapshots.length > 0;
    if (!this._dirty && !animated) return;
    this._dirty = false;

    const time = this.time;
    const fps = (this.source && this.source.fps) || 30;
    const frame = Math.floor(time * fps);
    const haveSource = !!this.source && (this._srcUploaded);
    const srcTex = haveSource ? this.sourceTex : this.placeholder;

    // --- цепочка проходов
    let cur = srcTex;
    let resultFbo = null;
    let toggle = 0;
    let active = 0;
    if (haveSource) {
      for (const p of this.passes) {
        if (!p.enabled) continue;
        const entry = this.programs.get(p.key);
        if (!entry || !entry.prog) continue;
        const dst = this.targets[toggle];
        this._runPass(entry, p.params, cur, dst, time, frame);
        cur = dst.tex; resultFbo = dst.fbo; toggle ^= 1; active++;
      }
    }
    this.lastResultFbo = resultFbo;

    // --- пиксель-инспектор (читаем из результата до display-прохода)
    if (this.inspectPoint && haveSource) this._readInspect(cur, resultFbo);

    this._present(cur, srcTex);
    this._finishFrame(active);
  }

  /** display-проход: рисует результат/оригинал/сравнение/разницу/альфу/сетку UV на canvas. */
  _present(resultTex, srcTex) {
    const gl = this.gl;
    const mode = this._snapshots.length ? VIEW_MODES.result : VIEW_MODES[this.viewMode];
    const D = this.display;
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    gl.viewport(0, 0, this.canvas.width, this.canvas.height);
    gl.useProgram(D.prog);
    gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, resultTex);
    gl.activeTexture(gl.TEXTURE1); gl.bindTexture(gl.TEXTURE_2D, srcTex);
    const u = D.uniforms;
    gl.uniform1i(u.get('u_result').loc, 0);
    gl.uniform1i(u.get('u_source').loc, 1);
    gl.uniform1i(u.get('u_mode').loc, mode);
    gl.uniform1f(u.get('u_split').loc, this.split);
    gl.uniform1f(u.get('u_diff_gain').loc, this.diffGain);
    gl.uniform2f(u.get('u_size').loc, this.canvas.width, this.canvas.height);
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
    gl.activeTexture(gl.TEXTURE0);
  }

  /** Снимки (toBlob нужно вызывать сразу после отрисовки: preserveDrawingBuffer = false) и статистика. */
  _finishFrame(active) {
    if (this._snapshots.length) {
      const pending = this._snapshots.splice(0);
      this.canvas.toBlob(blob => pending.forEach(r => r(blob)), 'image/png');
    }
    this._fpsFrames++;
    this.activePasses = active;
    const now = performance.now();
    if (now - this._fpsT >= 500) {
      this.stats = { fps: Math.round((this._fpsFrames * 1000) / (now - this._fpsT)), w: this.size.w, h: this.size.h, passes: active };
      this._fpsFrames = 0; this._fpsT = now;
      if (this.opts.onStats) this.opts.onStats(this.stats);
    }
  }

  /** Кадров/с за последние полсекунды; ``null`` — сцена статична и ничего не рисуется. */
  currentFps() { return this.stats && performance.now() - this._fpsT < 1500 ? this.stats.fps : null; }

  // ------------------------------------------------------------------------------ режим слоёв --
  /**
   * Включает режим слоёв (таймлайн): холст composition ``width × height`` (до ограничения maxDim).
   * Повторный вызов с другим размером меняет холст. Кадры подаются через ``setFrame``.
   */
  setComposition({ width, height, fps = 30 }) {
    const k = Math.min(1, this.opts.maxDim / Math.max(width, height));
    const size = { w: Math.max(16, Math.round(width * k)), h: Math.max(16, Math.round(height * k)) };
    const changed = !this._comp || this.size.w !== size.w || this.size.h !== size.h;
    this._comp = { width, height, fps };
    this.previewScale = k;
    if (changed) { this.size = size; this._resizeTargets(); }
    this._dirty = true;
  }

  get inComposition() { return !!this._comp; }

  /** Возврат к обычному режиму с одним источником. */
  clearComposition() {
    if (!this._comp) return;
    this._comp = null;
    this._frame = null;
    this._freeLayerTextures(true);
    this._freeCompTargets();
    this._dirty = true;
  }

  /**
   * Подаёт кадр композиции.
   * @param {{layers: Array<{id:string, opacity:number, blend:string, clip: null|{id:string, src:object|null, passes:Array, time:number, frame:number}}>,
   *          master: {passes: Array, time:number, frame:number}, animated: boolean}} f  слои снизу вверх
   */
  setFrame(f) { this._frame = f; this._dirty = true; }

  /** Принудительно перезалить кадр клипа (после seek). Без ``id`` — все. */
  invalidateClip(id = null) {
    for (const [k, rt] of this._layerTex) if (id === null || k === id) rt.force = true;
    this._dirty = true;
  }

  _freeLayerTextures(all = false, now = performance.now()) {
    const gl = this.gl;
    for (const [k, rt] of this._layerTex) {
      if (all || now - rt.used > 4000) { gl.deleteTexture(rt.tex); this._layerTex.delete(k); }
    }
  }

  _clipTexture(id, src) {
    let rt = this._layerTex.get(id);
    if (!rt || rt.src !== src) {
      if (rt) this.gl.deleteTexture(rt.tex);
      rt = { tex: this._makeTexture(2, 2, null), src, uploaded: false, lastTime: -1, force: true, used: 0 };
      this._layerTex.set(id, rt);
    }
    rt.used = performance.now();
    return rt;
  }

  _uploadClip(rt) {
    const src = rt.src, gl = this.gl;
    if (src.type === 'video') {
      const v = src.el;
      if (v.readyState < 2) return rt.uploaded;
      if (!rt.force && rt.uploaded && v.currentTime === rt.lastTime) return true;
      rt.lastTime = v.currentTime;
    } else if (rt.uploaded && !rt.force) {
      return true;
    }
    gl.bindTexture(gl.TEXTURE_2D, rt.tex);
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true);
    gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false);
    gl.pixelStorei(gl.UNPACK_COLORSPACE_CONVERSION_WEBGL, gl.NONE);
    try {
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, gl.RGBA, gl.UNSIGNED_BYTE, src.el);
      rt.uploaded = true; rt.force = false;
    } catch (e) {
      if (this.opts.onError) this.opts.onError('source', e);
    }
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
    return rt.uploaded;
  }

  /** Кадр клипа → ``dst`` с подгонкой «вписать», масштабом ``scale``, смещением ``(x, y)`` и поворотом ``rotation``. */
  _drawFit(rt, dst, scale = 1, x = 0, y = 0, rotation = 0) {
    const gl = this.gl;
    const { w, h } = this.size;
    const ca = w / h, sa = rt.src.width / rt.src.height;
    let sx = 1, sy = 1;
    if (Math.abs(sa - ca) > 1e-4) { if (sa > ca) sy = ca / sa; else sx = sa / ca; }
    const sc = Number.isFinite(scale) && scale > 0 ? scale : 1;
    const ox = Number.isFinite(x) ? x : 0, oy = Number.isFinite(y) ? y : 0;
    const rot = Number.isFinite(rotation) ? rotation : 0;
    const rad = rot * Math.PI / 180;
    sx *= sc; sy *= sc;
    gl.bindFramebuffer(gl.FRAMEBUFFER, dst.fbo);
    gl.viewport(0, 0, w, h);
    gl.useProgram(this.fit.prog);
    gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, rt.tex);
    gl.uniform1i(this.fit.uniforms.get('u_tex').loc, 0);
    gl.uniform4f(this.fit.uniforms.get('u_rect').loc, 0.5 + ox, 0.5 - oy, sx, sy);
    gl.uniform2f(this.fit.uniforms.get('u_canvas_size').loc, w, h);
    gl.uniform2f(this.fit.uniforms.get('u_rot').loc, Math.cos(rad), Math.sin(rad));
    gl.uniform1f(this.fit.uniforms.get('u_bg_alpha').loc, (Math.abs(sc - 1) > 1e-4 || Math.abs(ox) > 1e-4 || Math.abs(oy) > 1e-4 || Math.abs(rot) > 1e-4) ? 0.0 : 1.0);
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
  }

  /** Накладывает ``srcTex`` на накопленный результат ``st`` (ping-pong по двум целям). */
  _compositeStep(st, srcTex, opacity, blend) {
    const gl = this.gl;
    const { w, h } = this.size;
    const dst = st.targets[st.next];
    gl.bindFramebuffer(gl.FRAMEBUFFER, dst.fbo);
    gl.viewport(0, 0, w, h);
    gl.useProgram(this.compositor.prog);
    gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, st.cur ? st.cur.tex : this.placeholder);
    gl.activeTexture(gl.TEXTURE1); gl.bindTexture(gl.TEXTURE_2D, srcTex);
    const u = this.compositor.uniforms;
    gl.uniform1i(u.get('u_dst').loc, 0);
    gl.uniform1i(u.get('u_src').loc, 1);
    gl.uniform1f(u.get('u_opacity').loc, Math.min(1, Math.max(0, opacity)));
    gl.uniform1i(u.get('u_blend').loc, BLEND_INDEX[blend] ?? 0);
    gl.uniform1i(u.get('u_has_dst').loc, st.cur ? 1 : 0);
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
    gl.activeTexture(gl.TEXTURE0);
    st.cur = dst;
    st.next ^= 1;
  }

  _runChain(passes, startTex, time, frame, originalTex) {
    let cur = startTex, toggle = 0, active = 0, fbo = null;
    for (const p of passes || []) {
      if (!p.enabled) continue;
      const entry = this.programs.get(p.key);
      if (!entry || !entry.prog) continue;
      const dst = this.targets[toggle];
      this._runPass(entry, p.params, cur, dst, time, frame, originalTex);
      cur = dst.tex; fbo = dst.fbo; toggle ^= 1; active++;
    }
    return { tex: cur, fbo, active };
  }

  _renderComposition() {
    const gl = this.gl;
    const f = this._frame || { layers: [], master: { passes: [], time: 0, frame: 0 }, animated: false };
    const animated = !!f.animated || this._snapshots.length > 0;
    // Новые кадры видео: если хоть один изменился — перерисовываем
    let changed = false;
    for (const L of f.layers) {
      const c = L.clip;
      if (!c || !c.src) continue;
      const rt = this._clipTexture(c.id, c.src);
      const before = rt.lastTime, was = rt.uploaded, force = rt.force;
      this._uploadClip(rt);
      if (rt.lastTime !== before || rt.uploaded !== was || force) changed = true;
    }
    if (!this._dirty && !animated && !changed) return;
    this._dirty = false;

    const T = this._ensureCompTargets();
    const needRaw = !this._snapshots.length && ['source', 'split', 'diff'].includes(this.viewMode);
    const accSt = { targets: T.acc, cur: null, next: 0 };
    const rawSt = { targets: T.raw, cur: null, next: 0 };
    let active = 0;
    for (const L of f.layers) {
      const c = L.clip;
      if (!c || !c.src) continue;
      const rt = this._layerTex.get(c.id);
      if (!rt || !rt.uploaded) continue;                 // кадр ещё не готов — слой пока пропускаем
      this._drawFit(rt, T.base, c.scale ?? 1, c.x ?? 0, c.y ?? 0, c.rotation ?? 0);
      const chain = this._runChain(c.passes, T.base.tex, c.time, c.frame, T.base.tex);
      active += chain.active;
      this._compositeStep(accSt, chain.tex, L.opacity, L.blend);
      if (needRaw) this._compositeStep(rawSt, T.base.tex, L.opacity, L.blend);
    }
    let result = accSt.cur;
    if (!result) {                                        // ни одного клипа под плейхедом — прозрачная пустота
      result = T.acc[0];
      gl.bindFramebuffer(gl.FRAMEBUFFER, result.fbo);
      gl.viewport(0, 0, this.size.w, this.size.h);
      gl.clearColor(0, 0, 0, 0);
      gl.clear(gl.COLOR_BUFFER_BIT);
    }
    let finalTex = result.tex, finalFbo = result.fbo;
    const master = f.master || { passes: [] };
    if (master.passes && master.passes.length) {
      const m = this._runChain(master.passes, result.tex, master.time || 0, master.frame || 0, result.tex);
      if (m.active) { finalTex = m.tex; finalFbo = m.fbo; active += m.active; }
    }
    this.lastResultFbo = finalFbo;
    if (this.inspectPoint) this._readInspect(finalTex, finalFbo);
    this._present(finalTex, needRaw && rawSt.cur ? rawSt.cur.tex : finalTex);
    this._finishFrame(active);
    const now = performance.now();
    if (now - this._lastSweep > 1500) { this._lastSweep = now; this._freeLayerTextures(false, now); }
  }

  _readInspect(resultTex, resultFbo) {
    const gl = this.gl;
    let fbo = resultFbo;
    let rw = this.size.w, rh = this.size.h;
    if (!fbo) {
      if (!this._srcFbo) {
        this._srcFbo = gl.createFramebuffer();
        gl.bindFramebuffer(gl.FRAMEBUFFER, this._srcFbo);
        gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, this.sourceTex, 0);
      }
      fbo = this._srcFbo;
      rw = this.source.width; rh = this.source.height;
    }
    const { x, y } = this.inspectPoint;
    const px = Math.min(rw - 1, Math.max(0, Math.round(x * rw / this.size.w)));
    const py = Math.min(rh - 1, Math.max(0, Math.round(y * rh / this.size.h)));
    const buf = new Uint8Array(4);
    gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
    gl.readPixels(px, py, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, buf);
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    this.inspectValue = { x, y, uv: [(x + 0.5) / this.size.w, (y + 0.5) / this.size.h], rgba: [...buf] };
    if (this.opts.onInspect) this.opts.onInspect(this.inspectValue);
  }

  // --------------------------------------------------------------------------------- прочее --
  /** PNG-снимок результата (без режимов отладки). */
  snapshot() {
    return new Promise(resolve => { this._snapshots.push(resolve); this._dirty = true; });
  }

  /** Полный кадр результата как RGBA (строки снизу вверх) — для тестов и сверки с сервером. */
  readResult() {
    const gl = this.gl;
    this._dirty = true;
    this.renderFrame();
    const { w, h } = this.size;
    const fbo = this.lastResultFbo || (this._srcFbo ||= (() => {
      const f = gl.createFramebuffer();
      gl.bindFramebuffer(gl.FRAMEBUFFER, f);
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, this.sourceTex, 0);
      return f;
    })());
    const buf = new Uint8Array(w * h * 4);
    gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
    gl.readPixels(0, 0, w, h, gl.RGBA, gl.UNSIGNED_BYTE, buf);
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    return { w, h, data: buf };
  }

  debugInfo() {
    return { ...this.info, size: this.size, passes: this.passes.length, programs: [...this.programs.keys()], viewMode: this.viewMode, time: this.time };
  }
}
