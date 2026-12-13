// Небольшие DOM-утилиты без зависимостей.

export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

/** h('div.card', {onclick}, 'text', child) — создаёт элемент. Класс можно писать как 'tag.a.b'. */
export function h(tagSpec, attrs = {}, ...children) {
  const [tag, ...classes] = tagSpec.split('.');
  const el = document.createElement(tag || 'div');
  if (classes.length) el.className = classes.join(' ');
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k === 'class') el.className += (el.className ? ' ' : '') + v;
    else if (k === 'style' && typeof v === 'object') Object.assign(el.style, v);
    else if (k === 'dataset') Object.assign(el.dataset, v);
    else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2).toLowerCase(), v);
    else if (k === 'html') el.innerHTML = v;
    else if (k in el && k !== 'list') { try { el[k] = v; } catch { el.setAttribute(k, v); } }
    else el.setAttribute(k, v === true ? '' : v);
  }
  for (const c of children.flat(Infinity)) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

export function clear(el) { while (el.firstChild) el.removeChild(el.firstChild); return el; }
export const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

export function debounce(fn, ms = 250) {
  let t = 0;
  const wrapped = (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
  wrapped.cancel = () => clearTimeout(t);
  wrapped.flush = (...a) => { clearTimeout(t); fn(...a); };
  return wrapped;
}

export function fmtBytes(n) {
  if (!Number.isFinite(n)) return '—';
  const u = ['Б', 'КБ', 'МБ', 'ГБ', 'ТБ'];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n >= 100 || i === 0 ? Math.round(n) : n.toFixed(1)} ${u[i]}`;
}

export function fmtTime(sec) {
  if (!Number.isFinite(sec)) return '0:00';
  sec = Math.max(0, sec);
  const m = Math.floor(sec / 60), s = sec - m * 60;
  return `${m}:${s < 10 ? '0' : ''}${s.toFixed(sec < 60 ? 1 : 0)}`;
}

export function fmtEta(sec) {
  if (sec === null || sec === undefined || !Number.isFinite(sec)) return '';
  if (sec < 1) return 'меньше секунды';
  if (sec < 60) return `${Math.round(sec)} с`;
  return `${Math.floor(sec / 60)} мин ${Math.round(sec % 60)} с`;
}

export async function copyText(text) {
  try { await navigator.clipboard.writeText(text); return true; }
  catch {
    const ta = h('textarea', { value: text, style: { position: 'fixed', opacity: 0 } });
    document.body.append(ta); ta.select();
    let ok = false;
    try { ok = document.execCommand('copy'); } catch { ok = false; }
    ta.remove();
    return ok;
  }
}

export function downloadBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const a = h('a', { href: url, download: filename });
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 4000);
}

// ---- всплывающие уведомления
let toastHost = null;
export function toast(title, message = '', kind = 'info', ms = 4200) {
  if (!toastHost) {
    toastHost = document.getElementById('toasts') || h('div', { id: 'toasts' });
    if (!toastHost.isConnected) document.body.append(toastHost);
  }
  const el = h(`div.toast.${kind}`, {}, h('b', {}, title), message ? h('span', { class: 'small' }, message) : null);
  toastHost.append(el);
  const kill = () => el.remove();
  setTimeout(kill, ms);
  el.addEventListener('click', kill);
  return el;
}

export function setChip(el, kind, text) {
  el.className = `chip ${kind || ''}`.trim();
  if (text !== undefined) el.textContent = text;
}

export function storage(key, fallback) {
  try { const v = localStorage.getItem(`jclarity.${key}`); return v === null ? fallback : JSON.parse(v); } catch { return fallback; }
}
export function storeSet(key, value) {
  try { localStorage.setItem(`jclarity.${key}`, JSON.stringify(value)); } catch { /* приватный режим */ }
}
