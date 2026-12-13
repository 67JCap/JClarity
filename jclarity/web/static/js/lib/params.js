// Элементы управления параметрами шейдера: float/int (слайдер), bool, vec2–4, color.

import { h } from './dom.js';

const toHex = v => `#${[0, 1, 2].map(i => Math.round(Math.min(1, Math.max(0, v[i] ?? 0)) * 255).toString(16).padStart(2, '0')).join('')}`;
const fromHex = hex => [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16) / 255);
const fmt = v => (Number.isInteger(v) ? String(v) : (+v).toFixed(Math.abs(v) < 1 ? 3 : 2).replace(/0+$/, '').replace(/\.$/, ''));
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

export function defaultsOf(uniforms) {
  const out = {};
  for (const u of uniforms || []) out[u.name] = Array.isArray(u.default) ? [...u.default] : u.default;
  return out;
}

function range(u) {
  const isInt = u.type === 'int';
  let lo = u.min_val ?? 0, hi = u.max_val ?? (isInt ? 10 : 1);
  if (hi <= lo) hi = lo + 1;
  const step = u.step ?? (isInt ? 1 : (hi - lo) / 200);
  return { lo, hi, step };
}

function sliderRow(label, value, { lo, hi, step }, onInput, isInt) {
  const slider = h('input', { type: 'range', min: lo, max: hi, step, value });
  const number = h('input', { type: 'number', step: isInt ? 1 : 'any', value: fmt(value) });
  const apply = (v, fromNumber) => {
    if (!Number.isFinite(v)) return;
    if (isInt) v = Math.round(v);
    if (fromNumber) {
      if (v < +slider.min) slider.min = v;
      if (v > +slider.max) slider.max = v;
    }
    slider.value = v;
    if (!fromNumber || document.activeElement !== number) number.value = fmt(v);
    onInput(v);
  };
  slider.addEventListener('input', () => apply(parseFloat(slider.value), false));
  number.addEventListener('input', () => apply(parseFloat(number.value), true));
  number.addEventListener('change', () => { number.value = fmt(parseFloat(slider.value)); });
  return { slider, number, set(v) { slider.value = v; number.value = fmt(v); } };
}

/**
 * Рисует элементы управления в container.
 * @param {HTMLElement} container
 * @param {Array} uniforms  — UniformParam[] из результата компиляции
 * @param {Object} values   — текущие значения (изменяется на месте)
 * @param {(name, value) => void} onChange
 */
export function renderParams(container, uniforms, values, onChange) {
  container.textContent = '';
  if (!uniforms || !uniforms.length) {
    container.append(h('div', { class: 'muted small', style: { padding: '6px 0' } }, 'У этого шейдера нет настраиваемых параметров.'));
    return;
  }
  for (const u of uniforms) {
    if (!(u.name in values)) values[u.name] = Array.isArray(u.default) ? [...u.default] : u.default;
    const def = u.default;
    const reset = h('button', { class: 'reset-btn', title: 'Сбросить к значению по умолчанию', type: 'button' }, '↺');
    const row = h('div.param');
    const label = h('div.p-label', { title: u.description || u.name }, u.label || u.name, h('small', {}, u.name));
    row.append(label);
    const refreshReset = () => reset.classList.toggle('show', !same(values[u.name], def));

    const emit = v => { values[u.name] = v; refreshReset(); onChange(u.name, v); };
    const resetTo = ctrlSet => () => { const d = Array.isArray(def) ? [...def] : def; values[u.name] = d; ctrlSet(d); refreshReset(); onChange(u.name, d); };

    if (u.type === 'bool') {
      const cb = h('input', { type: 'checkbox', checked: !!values[u.name] });
      cb.addEventListener('change', () => emit(cb.checked));
      row.append(h('div.p-val', {}, reset, cb));
      reset.addEventListener('click', resetTo(v => { cb.checked = !!v; }));
    } else if (u.type === 'color') {
      const v = values[u.name];
      const color = h('input', { type: 'color', value: toHex(v) });
      const hasAlpha = Array.isArray(def) && def.length === 4;
      const alpha = hasAlpha ? h('input', { type: 'range', min: 0, max: 1, step: 0.01, value: v[3] ?? 1, style: { width: '70px' }, title: 'Прозрачность' }) : null;
      const send = () => { const rgb = fromHex(color.value); emit(hasAlpha ? [...rgb, parseFloat(alpha.value)] : rgb); };
      color.addEventListener('input', send);
      alpha && alpha.addEventListener('input', send);
      row.append(h('div.p-val', {}, reset, color, alpha));
      reset.addEventListener('click', resetTo(d => { color.value = toHex(d); if (alpha) alpha.value = d[3] ?? 1; }));
    } else if (u.type === 'vec2' || u.type === 'vec3' || u.type === 'vec4') {
      const n = +u.type.slice(3);
      const r = range(u);
      if (u.min_val == null) r.lo = -1;
      row.append(h('div.p-val', {}, reset));
      const ctrls = [];
      for (let i = 0; i < n; i++) {
        const s = sliderRow('xyzw'[i], (values[u.name] || [])[i] ?? 0, r, val => { const arr = [...values[u.name]]; arr[i] = val; emit(arr); }, false);
        ctrls.push(s);
        row.append(h('div.p-comp', {}, h('span', {}, 'xyzw'[i]), s.slider, s.number));
      }
      reset.addEventListener('click', resetTo(d => d.forEach((x, i) => ctrls[i] && ctrls[i].set(x))));
    } else {
      const isInt = u.type === 'int';
      const s = sliderRow(u.label || u.name, values[u.name] ?? 0, range(u), v => emit(v), isInt);
      row.append(h('div.p-val', {}, reset, s.number));
      row.append(h('div.p-slider', {}, s.slider));
      reset.addEventListener('click', resetTo(d => s.set(d)));
    }
    refreshReset();
    container.append(row);
  }
}
