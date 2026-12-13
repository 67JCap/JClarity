// Представление таймлайна: линейка, слои (дорожки) с клипами, плейхед, перетаскивание, обрезка краёв, масштаб.
// Модель и правила редактирования — в timeline_model.js; здесь только DOM и жесты. Любое изменение проекта идёт
// через host.begin() → правки → host.commit(), чтобы студия могла вести историю отмены.

import { h, clear, clamp } from './dom.js';
import { iconSvg } from './icons.js';
import * as M from './timeline_model.js';

export const HEAD_W = 176;     // ширина заголовка слоя
export const ROW_H = 60;       // высота слоя
const RULER_H = 28;
const MIN_PPS = 3, MAX_PPS = 900;
const SNAP_PX = 8;             // «притяжение» к краям соседей и плейхеду, пикселей
const DRAG_PX = 3;             // с какого смещения жест считается перетаскиванием, а не щелчком

const STEPS = [0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 1200, 3600];
const SUBDIV = { 0.05: 5, 0.1: 5, 0.2: 4, 0.5: 5, 1: 5, 2: 4, 5: 5, 10: 5, 15: 3, 30: 6, 60: 6, 120: 4, 300: 5, 600: 5, 1200: 4, 3600: 6 };

export function fmtClock(t, frac = 1) {
  t = Math.max(0, t);
  const m = Math.floor(t / 60);
  const s = t - m * 60;
  return `${m}:${s < 10 ? '0' : ''}${s.toFixed(frac)}`;
}

/** Лента миниатюр клипа: адрес, число плиток и ширина плитки (должна совпадать с jclarity/media/filmstrip.py). */
export function filmstripSpec(media, height = ROW_H - 2) {
  const tw = Math.max(2, Math.round(height * 16 / 9 / 2) * 2);
  if (!media) return null;
  if (media.kind === 'testcard') return { url: `/api/media/testcard?w=${tw * 2}&h=${height * 2}&variant=${media.variant || 'colorbars'}`, count: 1, tw };
  if (!media.path) return null;
  const path = encodeURIComponent(media.path);
  if (media.kind === 'image') return { url: `/api/media/filmstrip?path=${path}&count=1&height=${height}`, count: 1, tw };
  const dur = (media.info && media.info.duration_sec) || 0;
  const count = clamp(Math.ceil(dur / 2), 6, 60);
  return { url: `/api/media/filmstrip?path=${path}&count=${count}&height=${height}`, count, tw };
}

export class TimelineView {
  /**
   * @param {HTMLElement} root  прокручиваемый контейнер
   * @param {object} host       связь со студией (см. методы ниже)
   */
  constructor(root, host) {
    this.root = root;
    this.host = host;
    this.pps = 80;
    this.snap = true;
    this.rows = [];                 // [{layerId, row, head, lane}] сверху вниз
    this.clipEls = new Map();
    this.playhead = 0;
    this.gesture = null;
    this._pop = null;
    this._onMove = e => this._move(e);
    this._onUp = e => this._up(e);
    this._onKey = e => { if (e.key === 'Escape') this._cancelGesture(); };
    this._build();
  }

  // ------------------------------------------------------------------------------------- каркас --
  _build() {
    const r = this.root;
    clear(r);
    this.inner = h('div.tl-inner');
    this.corner = h('div.tl-corner', {}, h('span', {}, 'Слои'));
    this.ruler = h('div.tl-ruler');
    this.rulerRow = h('div.tl-rulerrow', {}, this.corner, this.ruler);
    this.rowsHost = h('div.tl-rows');
    this.phLine = h('div.tl-playhead', {}, h('div.tl-playhead-knob'));
    this.empty = h('div.tl-empty', {}, h('div', {}, 'Таймлайн пуст'), h('small', {}, 'Перетащите файлы на окно или добавьте клип из медиатеки слева'));
    this.inner.append(this.rulerRow, this.rowsHost, this.phLine, this.empty);
    r.append(this.inner);

    this.ruler.addEventListener('pointerdown', e => this._startScrub(e));
    r.addEventListener('wheel', e => this._wheel(e), { passive: false });
    r.addEventListener('scroll', () => this._dismissPop(), { passive: true });
    this._ro = new ResizeObserver(() => { clearTimeout(this._roT); this._roT = setTimeout(() => this.render(), 60); });
    this._ro.observe(r);
  }

  get project() { return this.host.project(); }
  timeAtClientX(x) { return (x - this.ruler.getBoundingClientRect().left) / this.pps; }
  _xOf(t) { return HEAD_W + t * this.pps; }

  // ----------------------------------------------------------------------------------- рисование --
  render() {
    const p = this.project;
    const dur = M.totalDuration(p, { all: true });
    const viewSec = Math.max(0, (this.root.clientWidth - HEAD_W)) / this.pps;
    this.contentSec = Math.max(dur + Math.max(6, dur * 0.2), viewSec);
    this.inner.style.width = `${HEAD_W + Math.ceil(this.contentSec * this.pps)}px`;
    this._renderRuler();
    this._renderRows();
    this.empty.hidden = p.clips.length > 0;
    this.refreshSelection();
    this.setPlayhead(this.playhead);
  }

  _renderRuler() {
    const pps = this.pps, W = Math.ceil(this.contentSec * pps);
    clear(this.ruler);
    this.ruler.style.width = `${W}px`;
    const step = STEPS.find(s => s * pps >= 84) || STEPS[STEPS.length - 1];
    const sub = SUBDIV[step] || 5;
    const minor = step / sub;
    const frag = document.createDocumentFragment();
    const digits = step >= 1 ? 0 : step >= 0.1 ? 1 : 2;
    for (let i = 0, t = 0; t <= this.contentSec + 1e-9; i++, t = i * minor) {
      const major = i % sub === 0;
      const tick = h(major ? 'div.tl-tick.major' : 'div.tl-tick', { style: { left: `${t * pps}px` } });
      if (major) tick.append(h('span', {}, fmtClock(t, digits)));
      frag.append(tick);
    }
    this.ruler.append(frag);
  }

  _renderRows() {
    const p = this.project;
    clear(this.rowsHost);
    this.rows = [];
    this.clipEls.clear();
    const W = Math.ceil(this.contentSec * this.pps);
    for (let i = p.layers.length - 1; i >= 0; i--) {                    // верхний слой — первая строка
      const layer = p.layers[i];
      const head = this._buildHead(layer, i);
      const lane = h('div.tl-lane', { dataset: { layer: layer.id }, style: { width: `${W}px` } });
      for (const c of M.clipsOf(p, layer.id)) lane.append(this._buildClip(c));
      const row = h('div.tl-row', { dataset: { layer: layer.id }, style: { height: `${ROW_H}px` } }, head, lane);
      this._bindLane(lane, layer);
      this.rowsHost.append(row);
      this.rows.push({ layerId: layer.id, row, head, lane });
    }
    this.layoutClips();
  }

  _btn(icon, title, act, on = false) {
    return h('button.tl-ib', { type: 'button', title, class: on ? 'on' : '', dataset: { act }, html: iconSvg(icon, 14) });
  }

  _buildHead(layer, index) {
    const name = h('span.tl-lname', { title: 'Дважды щёлкните, чтобы переименовать' }, layer.name || `V${index + 1}`);
    const top = h('div.tl-head-top', {}, name,
      this._btn('up', 'Поднять слой (поверх остальных)', 'up'), this._btn('down', 'Опустить слой', 'down'));
    const btns = h('div.tl-head-btns', {},
      this._btn(layer.visible ? 'eye' : 'eyeoff', layer.visible ? 'Слой виден — нажмите, чтобы скрыть' : 'Слой скрыт — нажмите, чтобы показать', 'vis', !layer.visible),
      this._btn(layer.muted ? 'mute' : 'volume', layer.muted ? 'Звук слоя выключен' : 'Звук слоя включён', 'mute', layer.muted),
      this._btn(layer.locked ? 'lock' : 'unlock', layer.locked ? 'Слой заблокирован' : 'Заблокировать слой от правок', 'lock', layer.locked),
      this._btn('gear', 'Непрозрачность, режим наложения, удаление', 'cfg'),
      h('span.tl-opa', { title: 'Непрозрачность слоя' }, layer.opacity < 1 ? `${Math.round(layer.opacity * 100)}%` : ''));
    const head = h('div.tl-head', { class: `${layer.id === this.host.activeLayer() ? 'active' : ''} ${layer.visible ? '' : 'off'}`, dataset: { layer: layer.id } }, top, btns);
    head.addEventListener('pointerdown', e => { if (!e.target.closest('button')) this.host.setActiveLayer(layer.id); });
    name.addEventListener('dblclick', () => this._rename(name, layer));
    head.addEventListener('click', e => {
      const b = e.target.closest('button[data-act]');
      if (!b) return;
      e.stopPropagation();
      this._layerAction(layer.id, b.dataset.act, b);
    });
    return head;
  }

  _rename(el, layer) {
    const input = h('input.tl-lname-edit', { type: 'text', value: layer.name, maxLength: 24, spellcheck: false });
    el.replaceWith(input);
    input.focus(); input.select();
    const done = ok => {
      input.removeEventListener('blur', onBlur);
      if (ok && input.value.trim() && input.value.trim() !== layer.name) {
        this.host.begin(); layer.name = input.value.trim(); this.host.commit('Переименование слоя');
      } else this.render();
    };
    const onBlur = () => done(true);
    input.addEventListener('blur', onBlur);
    input.addEventListener('keydown', e => { e.stopPropagation(); if (e.key === 'Enter') done(true); else if (e.key === 'Escape') done(false); });
  }

  _layerAction(id, act, anchor) {
    const p = this.project;
    const layer = M.layerById(p, id);
    if (!layer) return;
    if (act === 'cfg') { this._openPop(layer, anchor); return; }
    this.host.begin();
    if (act === 'vis') layer.visible = !layer.visible;
    else if (act === 'mute') layer.muted = !layer.muted;
    else if (act === 'lock') layer.locked = !layer.locked;
    else if (act === 'up' || act === 'down') {
      if (!M.moveLayer(p, id, act === 'up' ? 1 : -1)) { this.host.abort(); return; }
    }
    this.host.commit(act === 'up' || act === 'down' ? 'Порядок слоёв' : 'Свойства слоя');
  }

  // ------------------------------------------------------------------------------ окно настроек слоя --
  _openPop(layer, anchor) {
    const r = anchor.getBoundingClientRect();           // до закрытия прежнего окна: оно перерисует таймлайн
    this._dismissPop();
    const p = this.project;
    this.host.begin();
    const opa = h('input', { type: 'range', min: 0, max: 100, step: 1, value: Math.round(layer.opacity * 100) });
    const opaVal = h('b', {}, `${Math.round(layer.opacity * 100)}%`);
    opa.addEventListener('input', () => { layer.opacity = +opa.value / 100; opaVal.textContent = `${opa.value}%`; this.host.live(); });
    const blend = h('select', {}, ...M.BLEND_MODES.map(b => h('option', { value: b, selected: b === layer.blend }, M.BLEND_LABELS[b])));
    blend.addEventListener('change', () => { layer.blend = blend.value; this.host.live(); });
    const gaps = h('button.btn.xs', { type: 'button', title: 'Сдвинуть клипы слоя друг к другу, убрав пустые места' }, 'Убрать пропуски');
    gaps.addEventListener('click', () => { M.closeGaps(p, layer.id); this.layoutClips(); this.host.live(); });
    const del = h('button.btn.xs.danger', { type: 'button' }, 'Удалить слой');
    del.addEventListener('click', () => {
      const n = M.clipsOf(p, layer.id).length;
      if (p.layers.length <= 1) { this.host.toast('Нельзя удалить единственный слой', '', 'warn'); return; }
      if (n && !confirm(`Удалить слой «${layer.name}» вместе с клипами (${n})?`)) return;
      M.removeLayer(p, layer.id);
      this.host.select([]);
      this._dismissPop();
    });
    const pop = h('div.tl-pop', {},
      h('div.tl-pop-t', {}, `Слой «${layer.name}»`),
      h('label.field', {}, h('span', {}, 'Непрозрачность ', opaVal), opa),
      h('label.field', {}, 'Режим наложения', blend),
      h('div.row', { style: { marginTop: '8px' } }, gaps, h('span.grow'), del));
    document.body.append(pop);
    pop.style.left = `${clamp(r.left, 8, window.innerWidth - 248)}px`;
    pop.style.top = `${Math.max(8, Math.min(r.bottom + 6, window.innerHeight - pop.offsetHeight - 8))}px`;
    this._pop = pop;
    this._popOut = e => { if (!pop.contains(e.target)) this._dismissPop(); };
    setTimeout(() => window.addEventListener('pointerdown', this._popOut, true), 0);
  }

  _closePop() {
    if (!this._pop) return false;
    this._pop.remove();
    this._pop = null;
    window.removeEventListener('pointerdown', this._popOut, true);
    return true;
  }

  /** Закрывает окно настроек и фиксирует изменения слоя одной записью в истории. */
  _dismissPop() {
    if (this._closePop()) this.host.commit('Свойства слоя');
  }

  // ------------------------------------------------------------------------------------------ клипы --
  _buildClip(c) {
    const p = this.project;
    const m = M.mediaOf(p, c);
    const el = h('div.tl-clip', { dataset: { id: c.id }, class: m ? m.kind : '' },
      h('div.tl-thumbs'),
      h('div.tl-label', {}, h('span.n'), h('small.d')),
      h('span.tl-fx'),
      h('div.tl-handle.l', { title: 'Потяните, чтобы обрезать начало' }), h('div.tl-handle.r', { title: 'Потяните, чтобы обрезать конец' }));
    el.addEventListener('pointerdown', e => this._clipDown(e, c, el));
    this.clipEls.set(c.id, el);
    return el;
  }

  /** Расставляет клипы по модели (без пересборки DOM): используется и при перетаскивании. */
  layoutClips() {
    const p = this.project;
    for (const [id, el] of this.clipEls) {
      const c = M.clipById(p, id);
      if (!c) continue;
      const lane = this.rows.find(r => r.layerId === c.layer)?.lane;
      if (lane && el.parentElement !== lane) lane.append(el);
      const layer = M.layerById(p, c.layer);
      el.style.left = `${c.offset * this.pps}px`;
      el.style.width = `${Math.max(2, c.dur * this.pps)}px`;
      el.classList.toggle('disabled', !c.enabled);
      el.classList.toggle('locked', !!layer?.locked);
      el.querySelector('.n').textContent = c.name;
      el.querySelector('.d').textContent = fmtClock(c.dur, c.dur < 10 ? 2 : 1);
      el.title = `${c.name}\n${fmtClock(c.offset, 2)} → ${fmtClock(M.clipEnd(c), 2)}  (${c.dur.toFixed(2)} с)${c.passes.length ? `\nШейдеры: ${c.passes.map(x => x.shader).join(', ')}` : ''}`;
      const fx = el.querySelector('.tl-fx');
      const on = c.passes.filter(x => x.enabled && !x.missing).length;
      fx.textContent = on ? `fx ${on}` : '';
      fx.hidden = !on;
      this._thumbs(el, c);
    }
  }

  _thumbs(el, c) {
    const p = this.project;
    const m = M.mediaOf(p, c);
    const box = el.querySelector('.tl-thumbs');
    const key = `${c.media}|${Math.round(c.start * 100)}|${Math.round(c.dur * 100)}|${this.pps}`;
    if (box.dataset.key === key) return;
    box.dataset.key = key;
    clear(box);
    const spec = filmstripSpec(m, ROW_H - 2);
    if (!spec) return;
    const total = M.mediaDuration(m);
    const n = Math.min(400, Math.ceil((c.dur * this.pps) / spec.tw));
    const frag = document.createDocumentFragment();
    for (let i = 0; i < n; i++) {
      let idx = 0;
      if (spec.count > 1 && Number.isFinite(total) && total > 0) {
        const ts = c.start + ((i * spec.tw + spec.tw / 2) / this.pps);
        idx = clamp(Math.floor((ts / total) * spec.count), 0, spec.count - 1);
      }
      frag.append(h('i', { style: { width: `${spec.tw}px`, backgroundImage: `url("${spec.url}")`, backgroundSize: `${spec.count * spec.tw}px 100%`, backgroundPosition: `${-idx * spec.tw}px 0` } }));
    }
    box.append(frag);
  }

  refreshSelection() {
    const sel = this.host.selection();
    for (const [id, el] of this.clipEls) el.classList.toggle('selected', sel.has(id));
    const active = this.host.activeLayer();
    for (const r of this.rows) r.head.classList.toggle('active', r.layerId === active);
    this._refreshCounters();
  }

  _refreshCounters() { /* зарезервировано: счётчики в заголовке слоя при необходимости */ }

  // -------------------------------------------------------------------------------------- плейхед --
  setPlayhead(t, { follow = false } = {}) {
    this.playhead = Math.max(0, t);
    this.phLine.style.transform = `translateX(${this._xOf(this.playhead)}px)`;
    if (follow) {
      const r = this.root;
      const x = this.playhead * this.pps;
      const vis = r.clientWidth - HEAD_W;
      if (x < r.scrollLeft || x > r.scrollLeft + vis - 24) r.scrollLeft = Math.max(0, x - vis * 0.2);
    }
  }

  // ----------------------------------------------------------------------------------------- масштаб --
  setZoom(pps, anchor = null) {
    const next = clamp(pps, MIN_PPS, MAX_PPS);
    if (Math.abs(next - this.pps) < 1e-6) return;
    const rect = this.root.getBoundingClientRect();
    const t = anchor ? anchor.time : (this.root.scrollLeft + (this.root.clientWidth - HEAD_W) / 2) / this.pps;
    const screenX = anchor ? anchor.clientX - rect.left - HEAD_W : (this.root.clientWidth - HEAD_W) / 2;
    this.pps = next;
    this.render();
    this.root.scrollLeft = Math.max(0, t * this.pps - screenX);
    this.host.zoomChanged && this.host.zoomChanged(this.pps);
  }

  zoomBy(f, anchor = null) { this.setZoom(this.pps * f, anchor); }

  fit() {
    const dur = Math.max(M.totalDuration(this.project, { all: true }), 1);
    this.pps = clamp((this.root.clientWidth - HEAD_W - 40) / dur, MIN_PPS, MAX_PPS);
    this.render();
    this.root.scrollLeft = 0;
    this.host.zoomChanged && this.host.zoomChanged(this.pps);
  }

  _wheel(e) {
    if (!(e.ctrlKey || e.metaKey)) return;
    e.preventDefault();
    this.zoomBy(e.deltaY < 0 ? 1.15 : 1 / 1.15, { time: this.timeAtClientX(e.clientX), clientX: e.clientX });
  }

  // ---------------------------------------------------------------------------------------- жесты --
  _bindLane(lane, layer) {
    lane.addEventListener('pointerdown', e => {
      if (e.target.closest('.tl-clip')) return;
      this.host.setActiveLayer(layer.id);
      if (!e.shiftKey && !e.ctrlKey && !e.metaKey) this.host.select([]);
      this._startScrub(e);
    });
    lane.addEventListener('dragover', e => {
      if (![...(e.dataTransfer?.types || [])].includes('text/x-jclarity-media') || layer.locked) return;
      e.preventDefault(); e.dataTransfer.dropEffect = 'copy';
      lane.classList.add('drop');
    });
    lane.addEventListener('dragleave', () => lane.classList.remove('drop'));
    lane.addEventListener('drop', e => {
      lane.classList.remove('drop');
      const payload = e.dataTransfer?.getData('text/x-jclarity-media');
      if (!payload) return;
      e.preventDefault();
      this.host.dropMedia(payload, layer.id, Math.max(0, this.timeAtClientX(e.clientX)));
    });
  }

  _startScrub(e) {
    if (e.button !== 0) return;
    e.preventDefault();
    this.gesture = { mode: 'scrub' };
    this.host.seek(Math.max(0, this.timeAtClientX(e.clientX)), { scrub: true });
    window.addEventListener('pointermove', this._onMove);
    window.addEventListener('pointerup', this._onUp);
    window.addEventListener('pointercancel', this._onUp);
  }

  _clipDown(e, c, el) {
    if (e.button !== 0) return;
    e.stopPropagation();
    const p = this.project;
    const layer = M.layerById(p, c.layer);
    const additive = e.shiftKey || e.ctrlKey || e.metaKey;
    const sel = this.host.selection();
    if (additive) this.host.select([c.id], { toggle: true });
    else if (!sel.has(c.id) || sel.size > 1) this.host.select([c.id]);
    this.host.setActiveLayer(c.layer);
    if (additive || layer?.locked) return;
    const handle = e.target.closest('.tl-handle');
    this.gesture = {
      mode: handle ? (handle.classList.contains('l') ? 'trim-start' : 'trim-end') : 'move',
      id: c.id, x0: e.clientX, y0: e.clientY, moved: false,
      grab: this.timeAtClientX(e.clientX) - c.offset,
      orig: new Map(p.clips.map(x => [x.id, { offset: x.offset, start: x.start, dur: x.dur, layer: x.layer }])),
    };
    window.addEventListener('pointermove', this._onMove);
    window.addEventListener('pointerup', this._onUp);
    window.addEventListener('pointercancel', this._onUp);
    window.addEventListener('keydown', this._onKey);
  }

  _restore(g) {
    for (const x of this.project.clips) {
      const o = g.orig.get(x.id);
      if (o) { x.offset = o.offset; x.start = o.start; x.dur = o.dur; x.layer = o.layer; }
    }
  }

  _layerAtY(y, fallback) {
    const p = this.project;
    let hit = null;
    for (const r of this.rows) {
      const b = r.lane.getBoundingClientRect();
      if (y >= b.top && y < b.bottom) { hit = r; break; }
    }
    if (!hit && this.rows.length) hit = y < this.rows[0].lane.getBoundingClientRect().top ? this.rows[0] : this.rows[this.rows.length - 1];
    const layer = hit && M.layerById(p, hit.layerId);
    return layer && !layer.locked ? layer.id : fallback;
  }

  _snap(t, excludeIds) {
    if (!this.snap) return t;
    const pts = M.snapPoints(this.project, { exclude: excludeIds, playhead: this.host.playhead() });
    return M.snapTo(t, pts, SNAP_PX / this.pps);
  }

  _move(e) {
    const g = this.gesture;
    if (!g) return;
    if (g.mode === 'scrub') {
      this.host.seek(Math.max(0, this.timeAtClientX(e.clientX)), { scrub: true });
      this._autoScroll(e.clientX);
      return;
    }
    if (!g.moved) {
      if (Math.hypot(e.clientX - g.x0, e.clientY - g.y0) < DRAG_PX) return;
      g.moved = true;
      this.host.begin();
      this.root.classList.add('tl-dragging');
    }
    const p = this.project;
    const c = M.clipById(p, g.id);
    const o = g.orig.get(g.id);
    this._restore(g);
    const t = this.timeAtClientX(e.clientX);
    if (g.mode === 'move') {
      let desired = t - g.grab;
      // привязка: к краю или к плейхеду подходит либо начало, либо конец клипа — берём ближайшее
      const a = this._snap(desired, [c.id]);
      const b = this._snap(desired + c.dur, [c.id]) - c.dur;
      desired = Math.abs(a - desired) <= Math.abs(b - desired) ? a : b;
      const layerId = this._layerAtY(e.clientY, o.layer);
      M.placeClip(p, c, layerId, Math.max(0, desired));
    } else {
      const edge = g.mode === 'trim-start' ? 'start' : 'end';
      M.trimClip(p, c.id, edge, this._snap(t, [c.id]));
    }
    this.layoutClips();
    this.host.live();
    this._autoScroll(e.clientX);
  }

  _autoScroll(x) {
    const r = this.root, b = r.getBoundingClientRect();
    if (x > b.right - 36) r.scrollLeft += 18;
    else if (x < b.left + HEAD_W + 24) r.scrollLeft -= 18;
  }

  _endListeners() {
    window.removeEventListener('pointermove', this._onMove);
    window.removeEventListener('pointerup', this._onUp);
    window.removeEventListener('pointercancel', this._onUp);
    window.removeEventListener('keydown', this._onKey);
    this.root.classList.remove('tl-dragging');
  }

  _up(e) {
    const g = this.gesture;
    this.gesture = null;
    this._endListeners();
    if (!g || g.mode === 'scrub') return;
    if (!g.moved) {                                    // простой щелчок по клипу: выбрать и поставить плейхед в эту точку
      const c = M.clipById(this.project, g.id);
      if (c) this.host.seek(clamp(this.timeAtClientX(e.clientX), c.offset, M.clipEnd(c)), { scrub: false });
      return;
    }
    this.host.commit(g.mode === 'move' ? 'Перемещение клипа' : 'Обрезка клипа');
  }

  _cancelGesture() {
    const g = this.gesture;
    if (!g || g.mode === 'scrub') return;
    this.gesture = null;
    this._endListeners();
    if (g.moved) { this._restore(g); this.host.abort(); this.layoutClips(); this.host.live(); }
  }

  destroy() {
    this._endListeners();
    this._closePop();
    if (this._ro) this._ro.disconnect();
  }
}
