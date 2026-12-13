// Лёгкий редактор кода: textarea + подсвеченный слой + нумерация строк + маркеры ошибок.
// Без внешних библиотек (работает офлайн).

import { h } from './dom.js';

const KEYWORDS = new Set(('if else for while do return break continue discard switch case default struct static const uniform in out inout layout ' +
  'precision highp mediump lowp void true false import module namespace using typedef interface extension public private cbuffer ConstantBuffer ' +
  'ParameterBlock groupshared flat smooth varying attribute register where inline property get set let var func generic associatedtype ' +
  'extern export noinline').split(' '));
const TYPE_RE = /^(?:u?int|bool|float|half|double|uint)(?:[1-4](?:x[1-4])?)?$|^(?:[iub]?vec[234]|mat[234](?:x[234])?)$|^(?:Sampler|Texture|RWTexture|SamplerState|SamplerComparisonState|sampler|isampler|usampler|texture)\w*$/;
const BUILTINS = new Set(('texture texelFetch textureLod textureSize mix clamp smoothstep step fract floor ceil mod abs sign pow exp log sqrt inversesqrt ' +
  'length distance dot cross normalize reflect refract min max sin cos tan asin acos atan radians degrees dFdx dFdy fwidth lerp saturate frac mul ddx ddy ' +
  'rsqrt fmod Sample SampleLevel SampleBias SampleGrad Load GetDimensions round trunc transpose determinant inverse mad rcp isnan isinf any all select ' +
  'log2 exp2 lessThan greaterThan equal notEqual not sinh cosh tanh').split(' '));
const JC_VARS = /^(?:u_input_tex|u_source_tex|u_time|u_frame|u_resolution|u_mouse|v_uv|iTime|iResolution|iMouse|iFrame|iChannel[0-3]|mainImage|fragmentMain)$/;

const esc = s => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

export function highlight(src) {
  let out = '';
  let i = 0;
  const n = src.length;
  const span = (cls, text) => `<span class="${cls}">${esc(text)}</span>`;
  const isIdStart = c => /[A-Za-z_]/.test(c);
  const isId = c => /[A-Za-z0-9_]/.test(c);
  let lineStart = true;
  while (i < n) {
    const c = src[i];
    if (c === '\n') { out += '\n'; i++; lineStart = true; continue; }
    if (c === ' ' || c === '\t') { out += c; i++; continue; }
    if (c === '/' && src[i + 1] === '/') {
      let j = src.indexOf('\n', i); if (j < 0) j = n;
      const text = src.slice(i, j);
      out += /@param\b/.test(text) ? span('tok-ann', text) : span('tok-com', text);
      i = j; lineStart = false; continue;
    }
    if (c === '/' && src[i + 1] === '*') {
      let j = src.indexOf('*/', i + 2); j = j < 0 ? n : j + 2;
      out += span('tok-com', src.slice(i, j)); i = j; lineStart = false; continue;
    }
    if (c === '#' && lineStart) {
      let j = src.indexOf('\n', i); if (j < 0) j = n;
      out += span('tok-pre', src.slice(i, j)); i = j; continue;
    }
    lineStart = false;
    if (c === '"') {
      let j = i + 1;
      while (j < n && src[j] !== '"' && src[j] !== '\n') { if (src[j] === '\\') j++; j++; }
      j = Math.min(n, j + 1);
      out += span('tok-str', src.slice(i, j)); i = j; continue;
    }
    if (/[0-9]/.test(c) || (c === '.' && /[0-9]/.test(src[i + 1] || ''))) {
      let j = i;
      if (c === '0' && /[xX]/.test(src[i + 1] || '')) { j += 2; while (j < n && /[0-9a-fA-F]/.test(src[j])) j++; }
      else {
        while (j < n && /[0-9]/.test(src[j])) j++;
        if (src[j] === '.') { j++; while (j < n && /[0-9]/.test(src[j])) j++; }
        if (/[eE]/.test(src[j] || '') && /[0-9+\-]/.test(src[j + 1] || '')) { j += 2; while (j < n && /[0-9]/.test(src[j])) j++; }
      }
      while (j < n && /[fFuUlL]/.test(src[j])) j++;
      out += span('tok-num', src.slice(i, j)); i = j; continue;
    }
    if (isIdStart(c)) {
      let j = i + 1; while (j < n && isId(src[j])) j++;
      const w = src.slice(i, j);
      let cls = '';
      if (KEYWORDS.has(w)) cls = 'tok-kw';
      else if (JC_VARS.test(w)) cls = 'tok-jc';
      else if (TYPE_RE.test(w)) cls = 'tok-type';
      else if (BUILTINS.has(w) && src[j] === '(') cls = 'tok-fn';
      else if (src[j] === '(') cls = 'tok-call';
      out += cls ? span(cls, w) : esc(w);
      i = j; continue;
    }
    if (c === '[' && /\[\s*shader\s*\(/.test(src.slice(i, i + 20))) {
      const j = src.indexOf(']', i); const e = j < 0 ? n : j + 1;
      out += span('tok-attr', src.slice(i, e)); i = e; continue;
    }
    out += esc(c); i++;
  }
  return out + '\n';
}

export class CodeEditor {
  /**
   * @param {HTMLElement} host
   * @param {{onChange?: Function, onSave?: Function, onCompile?: Function}} handlers
   */
  constructor(host, handlers = {}) {
    this.h = handlers;
    this.diagnostics = [];
    this.lineHeight = 20;
    this.tabSize = 4;
    this.gutterInner = h('div.ed-gutter-inner');
    this.marks = h('div.ed-marks');
    this.pre = h('pre.ed-hl');
    this.layer = h('div.ed-layer', {}, this.marks, this.pre);
    this.ta = h('textarea.ed-input', { spellcheck: false, autocapitalize: 'off', autocomplete: 'off', wrap: 'off' });
    this.body = h('div.ed-body', {}, this.layer, this.ta);
    this.root = h('div.ed', {}, h('div.ed-gutter', {}, this.gutterInner), this.body);
    host.append(this.root);
    this._lines = 0;
    this._raf = 0;
    this.ta.addEventListener('input', () => { this._schedule(); this.h.onChange && this.h.onChange(this.ta.value); });
    this.ta.addEventListener('scroll', () => this._syncScroll());
    this.ta.addEventListener('keydown', e => this._onKey(e));
    new ResizeObserver(() => this._syncScroll()).observe(this.body);
    this._measure();
    this._render();
  }

  get value() { return this.ta.value; }
  set value(text) { this.ta.value = text; this._render(); this.ta.scrollTop = 0; this.ta.scrollLeft = 0; this._syncScroll(); }
  focus() { this.ta.focus(); }

  _measure() {
    const cs = getComputedStyle(this.ta);
    const c = document.createElement('canvas').getContext('2d');
    c.font = `${cs.fontSize} ${cs.fontFamily}`;
    this.charW = c.measureText('MMMMMMMMMMMMMMMMMMMM').width / 20;
    this.padL = parseFloat(cs.paddingLeft) || 12;
    this.padT = parseFloat(cs.paddingTop) || 8;
    const lh = parseFloat(cs.lineHeight);
    if (lh) this.lineHeight = lh;
  }

  _schedule() { if (!this._raf) this._raf = requestAnimationFrame(() => { this._raf = 0; this._render(); }); }

  _render() {
    const text = this.ta.value;
    this.pre.innerHTML = highlight(text);
    const lines = text.split('\n').length;
    if (lines !== this._lines) {
      this._lines = lines;
      this.gutterInner.textContent = '';
      const frag = document.createDocumentFragment();
      for (let i = 1; i <= lines; i++) frag.append(h('div.ed-ln', { dataset: { l: i } }, String(i)));
      this.gutterInner.append(frag);
      this._applyGutterMarks();
    }
    this.layer.style.minWidth = '100%';
    this._drawMarks();
  }

  _syncScroll() {
    const x = this.ta.scrollLeft, y = this.ta.scrollTop;
    this.layer.style.transform = `translate(${-x}px, ${-y}px)`;
    this.gutterInner.style.transform = `translateY(${-y}px)`;
  }

  /** @param {Array<{severity:string,line:number,column:number,end_line?:number,end_column?:number,message:string}>} list */
  setDiagnostics(list) {
    this.diagnostics = (list || []).filter(d => d.line > 0);
    this._applyGutterMarks();
    this._drawMarks();
  }

  _applyGutterMarks() {
    const worst = new Map();
    for (const d of this.diagnostics) {
      const prev = worst.get(d.line);
      if (!prev || (d.severity === 'error' && prev.severity !== 'error')) worst.set(d.line, d);
    }
    for (const el of this.gutterInner.children) {
      const d = worst.get(+el.dataset.l);
      el.className = 'ed-ln' + (d ? ` ${d.severity === 'error' ? 'err' : 'warn'}` : '');
      el.title = d ? d.message : '';
    }
  }

  _visualCol(lineText, col) {
    let v = 0;
    for (let i = 0; i < Math.min(col - 1, lineText.length); i++) v += lineText[i] === '\t' ? this.tabSize - (v % this.tabSize) : 1;
    return v + Math.max(0, col - 1 - lineText.length);
  }

  _drawMarks() {
    this.marks.textContent = '';
    const lines = this.ta.value.split('\n');
    const frag = document.createDocumentFragment();
    for (const d of this.diagnostics) {
      const cls = d.severity === 'error' ? 'err' : 'warn';
      const top = this.padT + (d.line - 1) * this.lineHeight;
      frag.append(h(`div.ed-errline.${cls}`, { style: { top: `${top}px`, height: `${this.lineHeight}px` } }));
      const text = lines[d.line - 1] ?? '';
      const c1 = d.column || 1;
      const endSame = !d.end_line || d.end_line === d.line;
      let c2 = d.end_column && endSame ? d.end_column : c1 + Math.max(1, (/^\S+/.exec(text.slice(c1 - 1)) || [''])[0].length);
      if (c2 <= c1) c2 = c1 + 1;
      const x1 = this._visualCol(text, c1), x2 = this._visualCol(text, c2);
      frag.append(h(`div.ed-squiggle.${cls}`, {
        style: { left: `${this.padL + x1 * this.charW}px`, top: `${top + this.lineHeight - 4}px`, width: `${Math.max(1, x2 - x1) * this.charW}px` },
        title: d.message,
      }));
    }
    this.marks.append(frag);
  }

  goto(line, col = 1) {
    const lines = this.ta.value.split('\n');
    line = Math.min(Math.max(1, line), lines.length);
    let pos = 0;
    for (let i = 0; i < line - 1; i++) pos += lines[i].length + 1;
    pos += Math.min(Math.max(0, col - 1), lines[line - 1].length);
    this.ta.focus();
    this.ta.setSelectionRange(pos, pos);
    const top = (line - 1) * this.lineHeight;
    if (top < this.ta.scrollTop || top > this.ta.scrollTop + this.ta.clientHeight - this.lineHeight * 3) {
      this.ta.scrollTop = Math.max(0, top - this.ta.clientHeight / 3);
    }
  }

  // --------------------------------------------------------------------------- клавиши --
  _insert(text) {
    this.ta.focus();
    if (!document.execCommand('insertText', false, text)) {
      const { selectionStart: s, selectionEnd: e } = this.ta;
      this.ta.setRangeText(text, s, e, 'end');
      this.ta.dispatchEvent(new Event('input'));
    }
  }

  _onKey(e) {
    const ta = this.ta;
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') { e.preventDefault(); this.h.onSave && this.h.onSave(); return; }
    if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') { e.preventDefault(); this.h.onCompile && this.h.onCompile(); return; }
    if ((e.ctrlKey || e.metaKey) && e.key === '/') { e.preventDefault(); this._toggleComment(); return; }
    if (e.key === 'Tab') {
      e.preventDefault();
      const { selectionStart: s, selectionEnd: en, value } = ta;
      if (s === en && !e.shiftKey) { this._insert(' '.repeat(this.tabSize)); return; }
      const ls = value.lastIndexOf('\n', s - 1) + 1;
      let le = value.indexOf('\n', en); if (le < 0) le = value.length;
      const block = value.slice(ls, le);
      const changed = e.shiftKey
        ? block.split('\n').map(l => l.replace(new RegExp(`^( {1,${this.tabSize}}|\\t)`), '')).join('\n')
        : block.split('\n').map(l => ' '.repeat(this.tabSize) + l).join('\n');
      ta.setSelectionRange(ls, le);
      this._insert(changed);
      ta.setSelectionRange(ls, ls + changed.length);
      return;
    }
    if (e.key === 'Enter' && !e.ctrlKey && !e.metaKey && !e.shiftKey) {
      const { selectionStart: s, value } = ta;
      const ls = value.lastIndexOf('\n', s - 1) + 1;
      const before = value.slice(ls, s);
      const indent = /^[ \t]*/.exec(before)[0];
      const opens = /[{(\[]\s*$/.test(before);
      e.preventDefault();
      this._insert('\n' + indent + (opens ? ' '.repeat(this.tabSize) : ''));
    }
  }

  _toggleComment() {
    const ta = this.ta;
    const { selectionStart: s, selectionEnd: en, value } = ta;
    const ls = value.lastIndexOf('\n', s - 1) + 1;
    let le = value.indexOf('\n', en); if (le < 0) le = value.length;
    const lines = value.slice(ls, le).split('\n');
    const allCommented = lines.every(l => /^\s*\/\//.test(l) || !l.trim());
    const out = lines.map(l => (allCommented ? l.replace(/^(\s*)\/\/ ?/, '$1') : l.replace(/^(\s*)/, '$1// '))).join('\n');
    ta.setSelectionRange(ls, le);
    this._insert(out);
    ta.setSelectionRange(ls, ls + out.length);
  }
}
