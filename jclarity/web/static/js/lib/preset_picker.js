// Быстрый поиск и выбор пресета пайплайна с подсказками и мгновенной загрузкой.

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

export function createPresetPicker({ input, list, onSelect, emptyText = 'Нет сохранённых пресетов' }) {
  let presets = [];
  let matches = [];
  let activeIndex = -1;

  function rankMatches(query) {
    if (!query) return [...presets];
    const q = query.toLowerCase();
    const scored = [];
    for (const p of presets) {
      const name = p.name.toLowerCase();
      const desc = (p.description || '').toLowerCase();
      const shaders = (p.shaders || []).join(' ').toLowerCase();
      const fmt = (p.format || '').toLowerCase();
      let score = -1;
      if (name === q) score = 0;
      else if (name.startsWith(q)) score = 1;
      else if (name.includes(q)) score = 2;
      else if (desc.includes(q)) score = 3;
      else if (shaders.includes(q) || fmt === q) score = 4;
      if (score >= 0) scored.push({ p, score });
    }
    scored.sort((a, b) => a.score - b.score || a.p.name.localeCompare(b.p.name));
    return scored.map(x => x.p);
  }

  function close() {
    list.hidden = true;
    activeIndex = -1;
  }

  function pick(preset) {
    input.value = preset.name;
    close();
    onSelect?.(preset);
  }

  function render({ showAll = false } = {}) {
    const raw = showAll ? '' : input.value.trim();
    const q = raw.toLowerCase();
    matches = rankMatches(q);
    clear(list);

    if (!presets.length) {
      list.append(h('div.shader-hint-empty', {}, emptyText));
      activeIndex = -1;
      list.hidden = false;
      return;
    }
    if (!matches.length) {
      list.append(h('div.shader-hint-empty', {}, `Пресет «${raw}» не найден`));
      activeIndex = -1;
      list.hidden = false;
      return;
    }

    if (activeIndex >= matches.length) activeIndex = matches.length - 1;
    if (activeIndex < 0) activeIndex = 0;

    matches.forEach((p, i) => {
      const badges = h('span.row', { style: { gap: '4px', flex: 'none' } },
        h('span.badge', {}, `${p.passes} пр.`),
        p.format ? h('span.badge.accent', {}, String(p.format).toUpperCase()) : null);
      const sub = p.description || (p.shaders && p.shaders.length ? p.shaders.join(' → ') : '');
      const item = h('div.shader-hint-item', {
        class: i === activeIndex ? 'active' : '',
        onmousedown: e => { e.preventDefault(); pick(p); },
      },
        h('div.shader-hint-top', {},
          h('span.shader-hint-name', {}, ...highlightMatch(p.name, q)),
          badges),
        sub ? h('div.shader-hint-desc', { title: sub }, sub) : null);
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
    if (!q) return { preset: null, reason: 'empty' };
    const exact = presets.find(p => p.name.toLowerCase() === q);
    if (exact) return { preset: exact, reason: 'exact' };
    const found = rankMatches(q);
    if (found.length === 1) return { preset: found[0], reason: 'unique' };
    if (found.length > 1) return { preset: null, reason: 'ambiguous', matches: found };
    return { preset: null, reason: 'not_found' };
  }

  input.addEventListener('focus', () => {
    const cur = input.value.trim();
    const isExact = cur && presets.some(p => p.name === cur);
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
        if (res.preset) pick(res.preset);
        else render();
      }
    } else if (e.key === 'Escape') {
      if (!list.hidden) { e.preventDefault(); close(); }
    }
  });

  input.addEventListener('blur', () => close());

  return {
    setPresets(next) {
      presets = Array.isArray(next) ? next : [];
      input.placeholder = presets.length ? `Поиск пресета… (${presets.length})` : 'Сохранённые пайплайны…';
    },
    setValue(val) { input.value = val || ''; },
    getValue() { return input.value; },
    resolve,
    open: () => render(),
    close,
  };
}
