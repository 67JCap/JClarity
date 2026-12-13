// Автодополнение для выбора шейдера по имени или описанию с клавиатурной навигацией.

import { h, clear } from './dom.js';

function highlightMatch(text, query) {
  if (!query) return [text];
  const idx = text.toLowerCase().indexOf(query);
  if (idx === -1) return [text];
  return [
    text.slice(0, idx),
    h('mark', {}, text.slice(idx, idx + query.length)),
    text.slice(idx + query.length),
  ];
}

export function createShaderPicker({ input, list, onSelect, emptyText = 'Нет доступных шейдеров', clearOnSelect = false }) {
  let shaders = [];
  let matches = [];
  let activeIndex = -1;

  function rankMatches(query) {
    if (!query) return [...shaders];
    const q = query.toLowerCase();
    const scored = [];
    for (const s of shaders) {
      const name = s.name.toLowerCase();
      const desc = (s.description || '').toLowerCase();
      let score = -1;
      if (name === q) score = 0;
      else if (name.startsWith(q)) score = 1;
      else if (name.includes(q)) score = 2;
      else if (desc.includes(q)) score = 3;
      if (score >= 0) scored.push({ s, score });
    }
    scored.sort((a, b) => a.score - b.score || a.s.name.localeCompare(b.s.name));
    return scored.map(x => x.s);
  }

  function close() {
    list.hidden = true;
    activeIndex = -1;
  }

  function pick(shader) {
    input.value = clearOnSelect ? '' : shader.name;
    close();
    onSelect?.(shader);
  }

  function render({ showAll = false } = {}) {
    const raw = showAll ? '' : input.value.trim();
    const q = raw.toLowerCase();
    matches = rankMatches(q);
    clear(list);

    if (!shaders.length) {
      list.append(h('div.shader-hint-empty', {}, emptyText));
      activeIndex = -1;
      list.hidden = false;
      return;
    }
    if (!matches.length) {
      list.append(h('div.shader-hint-empty', {}, `Шейдер «${raw}» не найден`));
      activeIndex = -1;
      list.hidden = false;
      return;
    }

    if (activeIndex >= matches.length) activeIndex = matches.length - 1;
    if (activeIndex < 0) activeIndex = 0;

    matches.forEach((s, i) => {
      const item = h('div.shader-hint-item', {
        class: i === activeIndex ? 'active' : '',
        onmousedown: e => { e.preventDefault(); pick(s); },
      },
        h('div.shader-hint-top', {},
          h('span.shader-hint-name', {}, ...highlightMatch(s.name, q)),
          s.language === 'glsl' ? h('span.badge', {}, 'GLSL') : null),
        s.description ? h('div.shader-hint-desc', { title: s.description }, s.description) : null);
      list.append(item);
    });
    list.hidden = false;
  }

  function updateActive() {
    const items = list.querySelectorAll('.shader-hint-item');
    items.forEach((el, i) => {
      const on = i === activeIndex;
      el.classList.toggle('active', on);
      if (on) el.scrollIntoView({ block: 'nearest' });
    });
  }

  function resolve(text) {
    const q = (text ?? input.value).trim().toLowerCase();
    if (!q) return { shader: null, reason: 'empty' };
    const exact = shaders.find(s => s.name.toLowerCase() === q || s.name.toLowerCase().replace(/\.[^.]+$/, '') === q);
    if (exact) return { shader: exact, reason: 'exact' };
    const found = rankMatches(q);
    if (found.length === 1) return { shader: found[0], reason: 'unique' };
    if (found.length > 1) return { shader: null, reason: 'ambiguous', matches: found };
    return { shader: null, reason: 'not_found' };
  }

  input.addEventListener('focus', () => {
    const cur = input.value.trim();
    const isExact = cur && shaders.some(s => s.name === cur);
    if (isExact) input.select();
    render({ showAll: isExact });
  });

  input.addEventListener('input', () => {
    activeIndex = 0;
    render();
  });

  input.addEventListener('keydown', e => {
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      if (list.hidden) render();
      else if (matches.length) { activeIndex = (activeIndex + 1) % matches.length; updateActive(); }
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      if (list.hidden) render();
      else if (matches.length) { activeIndex = (activeIndex - 1 + matches.length) % matches.length; updateActive(); }
    } else if (e.key === 'Enter') {
      e.preventDefault();
      if (!list.hidden && matches.length && activeIndex >= 0) {
        pick(matches[activeIndex]);
      } else {
        const res = resolve();
        if (res.shader) pick(res.shader);
        else render();
      }
    } else if (e.key === 'Escape') {
      if (!list.hidden) { e.preventDefault(); close(); }
    }
  });

  input.addEventListener('blur', () => close());

  return {
    setShaders(next) { shaders = Array.isArray(next) ? next : []; },
    setValue(val) { input.value = val || ''; },
    getValue() { return input.value; },
    resolve,
    open: () => render(),
    close,
  };
}
