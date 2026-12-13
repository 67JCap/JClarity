// JClarity — страница «Студия»: медиатека → таймлайн со слоями → предпросмотр → экспорт.
//
// Проект — это слои (дорожки) и клипы на них (jclarity/web/static/js/lib/timeline_model.js). У каждого клипа своя
// цепочка шейдеров, а «общая» цепочка применяется один раз к результату наложения всех слоёв. Карточка «Конвейер
// шейдеров» редактирует либо цепочку выбранного клипа, либо общую — это переключается областью (scope).

import { $, $$, h, clear, debounce, fmtBytes, fmtTime, fmtEta, copyText, downloadBlob, toast, setChip, storage, storeSet } from './lib/dom.js';
import { API } from './lib/api.js';
import { EventsClient, hotSwapCss } from './lib/events.js';
import { GLPreview } from './lib/gl.js';
import { classifyFile, installDropZone, KIND_LABEL, ACCEPT_ATTR } from './lib/source.js';
import { renderParams, defaultsOf } from './lib/params.js';
import { setIcon, iconSvg } from './lib/icons.js';
import { uploadMedia } from './lib/media.js';
import { createShaderPicker } from './lib/shader_picker.js';
import { createPresetPicker } from './lib/preset_picker.js';
import * as M from './lib/timeline_model.js';
import { TimelineView, fmtClock } from './lib/timeline_view.js';
import { Player } from './lib/player.js';

// ======================================================================================= состояние ==
const DEFAULT_EXPORT = {
  format: 'png', userPickedFormat: false, name: 'jclarity_render', overwrite: false, scope: 'all',
  fps: null, quality: 90, crf: 18, preset: 'medium', loop: 0, lossless: false,
  audio: true, background: '#000000', sizeMode: 'orig', scale: 1, width: null, height: null,
};
const FORMAT_GROUPS = [['image', 'Изображение'], ['animation', 'Анимация'], ['video', 'Видео'], ['sequence', 'Кадры']];
const HISTORY_LIMIT = 80;
const TL_MIN_H = 150;

const state = {
  caps: null, shaders: [], formats: [], presets: [], library: [],
  shaderCache: new Map(),         // имя → {compile, source}
  project: M.createProject(),
  selection: new Set(), activeLayer: 'layer_1', scope: 'clip',
  nextPassId: 1, variant: 'colorbars',
  view: 'result', zoom: 'fit', inspect: false,
  exp: { ...DEFAULT_EXPORT },
  history: { undo: [], redo: [], pending: null },
  tl: { pps: 80, snap: true, height: 290 },
  job: null, freshOutput: null, mediaMsg: null, busy: null,
  placeholderId: null,            // клип-заглушка (тест-карта, созданная автоматически): настоящий файл её заменяет
  nameTouched: false, activePreset: '', kindClass: null, optsKey: '',
  restored: false, sessionReady: false, ready: false,
};

let previewer = null;
let player = null;
let timeline = null;
let events = null;
let addShaderPicker = null;
let presetPicker = null;
const $id = id => document.getElementById(id);

// ----------------------------------------------------------------------------------- доступ к проекту --
const project = () => state.project;
const selectedClips = () => [...state.selection].map(id => M.clipById(state.project, id)).filter(Boolean);
const primaryClip = () => selectedClips().pop() || null;     // «главный» — выбранный последним
const mediaOfClip = c => (c ? state.project.media[c.media] || null : null);

/** Цепочка, которую сейчас редактирует карточка «Конвейер шейдеров» (или null, если клип не выбран). */
function chain() {
  if (state.scope === 'master') return state.project.masterPasses;
  const c = primaryClip();
  return c ? c.passes : null;
}
function* allPasses() {
  yield* state.project.masterPasses;
  for (const c of state.project.clips) yield* c.passes;
}
const nextPassId = () => `pass_${state.nextPassId++}`;

/** Следующий свободный номер проходов после загрузки проекта: id проходов не должны повторяться. */
function syncPassCounter() {
  let max = state.nextPassId - 1;
  for (const p of allPasses()) { const m = /^pass_(\d+)$/.exec(p.id || ''); if (m) max = Math.max(max, +m[1]); }
  state.nextPassId = max + 1;
}

// ======================================================================================== запуск ====
async function init() {
  if (!GLPreview.supported()) {
    $id('viewport').append(h('div.banner.err', { style: { margin: '20px' } },
      'WebGL2 недоступен в этом браузере. Включите аппаратное ускорение или обновите браузер (Chrome, Edge, Firefox, Safari 15+).'));
    return;
  }
  try {
    previewer = new GLPreview($id('glCanvas'), { onStats, onInspect, onError: (k, e) => setMedia(`Ошибка загрузки кадра (${k}): ${e.message}`, 'err') });
  } catch (e) {
    $id('viewport').append(h('div.banner.err', { style: { margin: '20px' } }, e.message));
    return;
  }
  player = new Player({
    previewer, getProject: project,
    onTime: onPlayerTime, onState: onPlayerState, onResize: layoutCanvas,
    onProxy: m => setMedia(`Предпросмотр «${m.name}» показывает облегчённую копию. Экспорт использует оригинал.`, 'info'),
    onError: msg => setMedia(msg, 'err'),
    onClearError: () => { if (state.mediaKind === 'err') setMedia(null); },
  });
  timeline = new TimelineView($id('tlScroll'), host);
  window.__jc = {                                       // отладочный доступ (тесты, консоль)
    state, previewer, player, timeline, model: M, buildSpec, addPass, applySpec,
    actions: { addTestcard, splitAtPlayhead, deleteSelected, duplicateSelected, undo, redo, selectClips: ids => host.select(ids), addLayer },
  };
  restoreUiPrefs();
  bindStaticUi();
  installDropZone({ overlay: $id('dropOverlay'), onFiles: handleFiles });

  events = new EventsClient({ onStatus: onEventsStatus });
  events.on('shader_updated', onShaderUpdated);
  events.on('shader_removed', onShaderRemoved);
  events.on('library_updated', msg => toast('Библиотека обновлена', `lib/${msg.file}: шейдеры перекомпилированы`, 'info', 2500));
  events.on('css_updated', msg => hotSwapCss(msg.file));
  events.on('ui_updated', () => setTimeout(() => location.reload(), 120));
  events.on('pipeline_updated', () => refreshPresets());
  events.on('pipeline_removed', () => refreshPresets());
  events.on('job_update', msg => onJobUpdate(msg.job));
  events.connect();

  previewer.start();
  await Promise.all([loadCaps(), loadShaders(), refreshPresets(), refreshOutputs(), refreshLibrary()]);
  renderFormats();
  mountIcons();
  await restoreSession();
  const add = new URLSearchParams(location.search).get('add');
  if (!state.project.clips.length) await addTestcard({ quiet: true });
  if (add) {
    if (state.scope === 'clip' && !primaryClip()) host.select([state.project.clips[0].id]);
    await addPassToChain(add);
    history.replaceState(null, '', '/');
  } else if (!allChainsHavePasses()) {
    const first = state.shaders.find(s => s.name === 'film_grade.slang') || state.shaders[0];
    if (first && state.scope === 'clip' && !primaryClip()?.passes.length) await addPass(first.name);
  }
  timeline.pps = state.tl.pps;
  timeline.snap = state.tl.snap;
  syncZoomSlider();
  applyTimelineHeight();
  timeline.render();
  if (!state.restored) timeline.fit();
  applyDefaultFormat();
  state.history.undo.length = 0;            // начальное состояние — не правка пользователя: отменять его нечем
  state.history.redo.length = 0;
  afterChange({ structure: false });
  state.ready = true;
  setInterval(updateTransport, 100);
  new ResizeObserver(layoutCanvas).observe($id('viewport'));
  layoutCanvas();
}

const allChainsHavePasses = () => { for (const _ of allPasses()) return true; return false; };

function mountIcons() {
  setIcon($id('btnPlay'), 'play');
  setIcon($id('btnToStart'), 'prev');
  setIcon($id('btnToEnd'), 'next');
  setIcon($id('btnStepBack'), 'stepback');
  setIcon($id('btnStepFwd'), 'stepfwd');
  setIcon($id('btnMute'), 'volume');
  setIcon($id('btnLoop'), 'loop');
  setIcon($id('btnSplit'), 'scissors', 'Разрезать', 14);
  setIcon($id('btnDelete'), 'trash', 'Удалить', 14);
  setIcon($id('btnRippleDelete'), 'ripple', 'Со сдвигом', 14);
  setIcon($id('btnDuplicate'), 'copy', 'Дубль', 14);
  setIcon($id('btnUndo'), 'undo', '', 14);
  setIcon($id('btnRedo'), 'redo', '', 14);
  setIcon($id('btnAddLayer'), 'layers', 'Слой', 14);
  setIcon($id('btnSnapTl'), 'magnet');
  setIcon($id('btnZoomOut'), 'zoomout');
  setIcon($id('btnZoomIn'), 'zoomin');
  setIcon($id('btnFit'), 'fit');
  setIcon($id('btnInspect'), 'inspect', 'Пиксель');
  setIcon($id('btnSnap'), 'camera', 'Кадр');
  const dzIcon = document.querySelector('.dz-icon'); if (dzIcon) dzIcon.innerHTML = iconSvg('upload', 30);
  const dropIcon = document.querySelector('.drop-icon'); if (dropIcon) dropIcon.innerHTML = iconSvg('upload', 54);
  setIcon($id('btnRun'), 'bolt', 'Обработать и сохранить', 18);
}

// ================================================================================= статус сервера =====
async function loadCaps() {
  try {
    state.caps = await API.capabilities();
    state.formats = state.caps.formats;
    const c = state.caps;
    setChip($id('chipSlang'), c.slang.available ? 'ok' : 'err', c.slang.available ? `Slang ${c.slang.version}` : 'Slang: не найден');
    $id('chipSlang').title = c.slang.available ? `Компилятор: ${c.slang.path}` : c.slang.message;
    setChip($id('chipFfmpeg'), c.ffmpeg.available ? 'ok' : 'warn', c.ffmpeg.available ? 'FFmpeg' : 'FFmpeg: нет (видео недоступно)');
    if (previewer) previewer.opts.maxDim = c.limits.preview_max_dimension;
    if (player) player.refresh();
    if (!c.slang.available) setBanner('slang', 'err', c.slang.message || 'Компилятор Slang не найден. Запустите install_windows.bat.');
  } catch (e) { toast('Нет связи с сервером', e.message, 'err'); }
}

function onEventsStatus(status, msg) {
  const chip = $id('chipHot');
  if (status === 'connected') setChip(chip, msg.hot_reload ? 'ok' : 'warn', msg.hot_reload ? 'Hot Reload: ВКЛ' : 'Hot Reload: выкл');
  else if (status === 'reconnecting') setChip(chip, 'warn', 'Сервер перезапускается…');
  else if (status === 'reloading') setChip(chip, 'ok', 'Обновление страницы…');
  else setChip(chip, 'err', 'Нет связи');
}
function pulseHot(text) {
  const chip = $id('chipHot');
  chip.classList.remove('pulse'); void chip.offsetWidth; chip.classList.add('pulse');
  if (text) chip.title = text;
}

// ============================================================================ история правок (отмена) ====
function snapshot() { return JSON.stringify(state.project); }

/** Начало правки: запоминаем состояние «до». Повторный вызов до commit/abort ничего не меняет. */
function begin() { if (state.history.pending === null) state.history.pending = snapshot(); }

/** Конец правки: если проект изменился — кладём «до» в историю; затем обновляем всё, что зависит от проекта. */
function commit(label = '') {
  const h0 = state.history;
  const before = h0.pending;
  h0.pending = null;
  if (before !== null && before !== snapshot()) {
    h0.undo.push(before);
    if (h0.undo.length > HISTORY_LIMIT) h0.undo.shift();
    h0.redo.length = 0;
  }
  afterChange({ structure: true });
}

function abort() { state.history.pending = null; }

function restoreSnapshot(json) {
  state.project = M.normalizeProject(JSON.parse(json));
  syncPassCounter();
  const ids = new Set(state.project.clips.map(c => c.id));
  state.selection = new Set([...state.selection].filter(id => ids.has(id)));
  if (!M.layerById(state.project, state.activeLayer)) state.activeLayer = state.project.layers[0].id;
  afterChange({ structure: true });
}

function undo() {
  const hs = state.history;
  if (!hs.undo.length) return;
  hs.redo.push(snapshot());
  restoreSnapshot(hs.undo.pop());
}
function redo() {
  const hs = state.history;
  if (!hs.redo.length) return;
  hs.undo.push(snapshot());
  restoreSnapshot(hs.redo.pop());
}

/** Единая точка «проект изменился»: плеер, таймлайн, карточки, спецификация, сессия. */
function afterChange({ structure = true } = {}) {
  if (!player) return;
  player.refresh();
  if (timeline) { if (structure) timeline.render(); else timeline.layoutClips(); }
  if (structure) applyDefaultFormat();
  renderSelectionUi();
  updateSummary();
  refreshSpecJson();
  updateToolbarState();
  saveSession();
}

// связь с представлением таймлайна
const host = {
  project, selection: () => state.selection, activeLayer: () => state.activeLayer, playhead: () => (player ? player.time : 0),
  begin, commit, abort,
  live() { if (player) { player.invalidate(); updateTransport(); } },
  seek(t) { player.seek(t); },
  select(ids, { toggle = false } = {}) {
    if (toggle) for (const id of ids) { if (state.selection.has(id)) state.selection.delete(id); else state.selection.add(id); }
    else state.selection = new Set(ids);
    const c = primaryClip();
    if (c) state.activeLayer = c.layer;
    timeline.refreshSelection();
    renderSelectionUi();
    updateToolbarState();
  },
  setActiveLayer(id) { if (state.activeLayer !== id) { state.activeLayer = id; timeline.refreshSelection(); } },
  dropMedia: (payload, layerId, t) => dropMedia(payload, layerId, t),
  toast,
  zoomChanged(pps) { state.tl.pps = pps; syncZoomSlider(); saveSession(); },
};

// ============================================================================== шейдеры и проходы ====
async function loadShaders() {
  try { state.shaders = (await API.shaders()).shaders; } catch (e) { toast('Не удалось получить список шейдеров', e.message, 'err'); }
  if (addShaderPicker) addShaderPicker.setShaders(state.shaders);
}

async function ensureShader(name, force = false) {
  if (!force && state.shaderCache.has(name)) return state.shaderCache.get(name);
  const data = await API.shader(name);
  const entry = { compile: data.compile_result, source: data.source };
  state.shaderCache.set(name, entry);
  previewer.setShader(name, entry.compile);
  return entry;
}

function passState(p) {
  const entry = state.shaderCache.get(p.shader);
  if (p.missing) return { kind: 'err', msg: 'Файл шейдера удалён с диска.', diags: [] };
  if (!entry) return { kind: 'load', msg: 'Загрузка…', diags: [] };
  const c = entry.compile;
  if (!c.success) return { kind: 'err', msg: 'Ошибка компиляции Slang', diags: (c.diagnostics || []).filter(d => d.severity === 'error') };
  const glErr = previewer.programs.get(p.shader)?.error;
  if (glErr) return { kind: 'err', msg: `Ошибка WebGL2 (${glErr.stage})`, diags: (glErr.errors || []).map(e => ({ line: e.line, message: e.message })) };
  return { kind: 'ok', msg: '', diags: [] };
}

/** Новый проход в активную цепочку (клип или общую). Возвращает проход или null. */
async function addPass(name, params = null, enabled = true, { append = false, target = null } = {}) {
  let entry;
  try { entry = await ensureShader(name); }
  catch (e) { toast('Не удалось добавить шейдер', e.message, 'err'); return null; }
  const list = target || chain();
  if (!list) { toast('Выберите клип', 'Шейдеры клипа настраиваются у выбранного клипа — щёлкните по нему на таймлайне.', 'warn', 3500); return null; }
  const p = { id: nextPassId(), shader: name, enabled, params: params ? { ...defaultsOf(entry.compile.uniforms), ...params } : defaultsOf(entry.compile.uniforms), collapsed: append ? list.length > 2 : false, missing: false };
  begin();
  if (append) list.push(p); else list.unshift(p);
  commit('Шейдер');
  renderPasses();
  return p;
}

/** Добавить шейдер, подобрав подходящую цепочку: если клип не выбран, а он на таймлайне один — берём его. */
async function addPassToChain(name) {
  if (state.scope === 'clip' && !primaryClip()) {
    const only = state.project.clips.length === 1 ? state.project.clips[0] : null;
    if (only) host.select([only.id]);
  }
  return addPass(name);
}

/** Изменилась цепочка: перерисовать превью, счётчики и значки fx на клипах. */
function syncPasses() {
  player.invalidate();
  const list = chain();
  $id('passCount').textContent = list ? list.length : 0;
  updateBanners();
  if (timeline) timeline.layoutClips();
  refreshSpecJson();
  saveSession();
}

function renderPasses() {
  const list = $id('passList');
  clear(list);
  const passes = chain();
  renderScopeUi();
  if (!passes) {
    list.append(h('div.empty-hint', {}, 'Клип не выбран.', h('br'), 'Щёлкните по клипу на таймлайне — здесь появятся его шейдеры.'));
    return;
  }
  if (!passes.length) {
    const what = state.scope === 'master' ? 'Общая цепочка пуста.' : 'У клипа нет шейдеров — он показывается как есть.';
    list.append(h('div.empty-hint', {}, what, h('br'), 'Добавьте шейдер выше или перетащите файл .slang / .glsl на окно.'));
    return;
  }
  passes.forEach((p, i) => list.append(buildPassCard(p, i)));
}

function buildPassCard(p, index) {
  const passes = chain();
  const st = passState(p);
  const entry = state.shaderCache.get(p.shader);
  const card = h('div.pass', { dataset: { id: p.id }, class: `${p.collapsed ? 'collapsed' : ''} ${p.enabled ? '' : 'disabled'}` });
  const grip = h('span.grip', { title: 'Перетащите, чтобы изменить порядок', html: iconSvg('grip', 14) });
  const cb = h('input', { type: 'checkbox', checked: p.enabled, title: 'Включить / отключить проход' });
  cb.addEventListener('change', () => { begin(); p.enabled = cb.checked; card.classList.toggle('disabled', !p.enabled); commit('Шейдер'); });
  const lang = entry ? entry.compile.language : '';
  const title = h('div.title', { title: `${p.shader} — свернуть / развернуть` }, `${index + 1}. ${p.shader}`, h('small', {}, lang === 'glsl' ? 'GLSL' : ''));
  title.addEventListener('click', () => { p.collapsed = !p.collapsed; card.classList.toggle('collapsed', p.collapsed); saveSession(); });
  const dot = h(`span.dot.${st.kind === 'ok' ? 'ok' : st.kind === 'err' ? 'err' : 'load'}`, { title: st.msg || 'Скомпилирован' });
  const mk = (ico, tip, fn, cls = '') => { const b = h(`button.btn.xs.ghost.icon${cls}`, { title: tip, type: 'button', html: iconSvg(ico, 14) }); b.addEventListener('click', fn); return b; };
  const head = h('div.pass-h', {}, grip, cb, title, dot);
  const tools = h('div.pass-tools', {},
    mk('up', 'Выше', () => movePass(index, -1)), mk('down', 'Ниже', () => movePass(index, 1)),
    mk('copy', 'Дублировать', () => duplicatePass(index)),
    mk('edit', 'Открыть в песочнице', () => { location.href = `/sandbox?shader=${encodeURIComponent(p.shader)}`; }),
    h('span.grow'),
    mk('close', 'Убрать из конвейера', () => { begin(); passes.splice(index, 1); commit('Шейдер'); renderPasses(); }, '.danger'));
  const body = h('div.pass-b');
  fillPassBody(p, body);
  card.append(head, tools, body);

  // перестановка перетаскиванием (тянем за «ручку»)
  grip.addEventListener('mousedown', () => { card.draggable = true; });
  card.addEventListener('dragend', () => { card.draggable = false; card.classList.remove('dragging'); $$('.pass').forEach(c => c.classList.remove('drop-before', 'drop-after')); });
  card.addEventListener('dragstart', e => { e.dataTransfer.setData('text/x-jclarity-pass', p.id); e.dataTransfer.effectAllowed = 'move'; card.classList.add('dragging'); });
  card.addEventListener('dragover', e => {
    if (!e.dataTransfer.types.includes('text/x-jclarity-pass')) return;
    e.preventDefault();
    const r = card.getBoundingClientRect(); const before = e.clientY < r.top + r.height / 2;
    card.classList.toggle('drop-before', before); card.classList.toggle('drop-after', !before);
  });
  card.addEventListener('dragleave', () => card.classList.remove('drop-before', 'drop-after'));
  card.addEventListener('drop', e => {
    const id = e.dataTransfer.getData('text/x-jclarity-pass');
    if (!id || id === p.id) return;
    e.preventDefault();
    const r = card.getBoundingClientRect(); const before = e.clientY < r.top + r.height / 2;
    begin();
    const from = passes.findIndex(x => x.id === id);
    if (from < 0) { abort(); return; }
    const [moved] = passes.splice(from, 1);
    let to = passes.findIndex(x => x.id === p.id);
    if (!before) to += 1;
    passes.splice(to, 0, moved);
    commit('Порядок шейдеров');
    renderPasses();
  });
  return card;
}

function fillPassBody(p, body) {
  clear(body);
  const st = passState(p);
  const entry = state.shaderCache.get(p.shader);
  if (st.kind === 'err') {
    const box = h('div.diag', {}, h('b', {}, st.msg));
    for (const d of st.diags.slice(0, 6)) box.append(h('div', {}, d.line ? `L${d.line}${d.column ? ':' + d.column : ''}  ` : '', d.full_message || d.message));
    if (!p.missing) box.append(h('div', { style: { marginTop: '4px' } }, h('a', { href: `/sandbox?shader=${encodeURIComponent(p.shader)}` }, 'Открыть в песочнице и исправить →')));
    body.append(box);
    if (entry && entry.compile.uniforms.length && st.kind === 'err' && !p.missing) body.append(h('div.small.muted', { style: { marginTop: '6px' } }, 'Предпросмотр использует последнюю рабочую версию шейдера.'));
  }
  if (entry) {
    const uniforms = entry.compile.uniforms.filter(u => u.declared !== false);
    const holder = h('div');
    body.append(holder);
    renderParams(holder, uniforms, p.params, () => { player.invalidate(); debouncedSpec(); });
  }
}

function refreshPassesUsing(name) {
  const passes = chain() || [];
  for (const p of passes) {
    if (p.shader !== name) continue;
    const card = $(`.pass[data-id="${p.id}"]`);
    if (!card) continue;
    card.replaceWith(buildPassCard(p, passes.indexOf(p)));
  }
}

function movePass(i, d) {
  const passes = chain();
  const j = i + d;
  if (!passes || j < 0 || j >= passes.length) return;
  begin();
  [passes[i], passes[j]] = [passes[j], passes[i]];
  commit('Порядок шейдеров');
  renderPasses();
}
function duplicatePass(i) {
  const passes = chain();
  if (!passes) return;
  const p = passes[i];
  begin();
  passes.splice(i + 1, 0, { ...p, id: nextPassId(), params: JSON.parse(JSON.stringify(p.params)) });
  commit('Шейдер');
  renderPasses();
}

/** Скопировать цепочку выбранного клипа во все остальные клипы. */
function chainToAll() {
  const src = primaryClip();
  if (!src) { toast('Выберите клип', 'Цепочку выбранного клипа можно скопировать во все остальные.', 'warn'); return; }
  const others = state.project.clips.filter(c => c.id !== src.id);
  if (!others.length) { toast('Других клипов нет', '', 'info', 1800); return; }
  if (others.some(c => c.passes.length) && !confirm(`Заменить шейдеры у остальных клипов (${others.length}) цепочкой клипа «${src.name}»?`)) return;
  begin();
  for (const c of others) c.passes = M.clonePasses(state.project, src.passes, nextPassId);
  commit('Цепочка на все клипы');
  toast('Шейдеры скопированы', `${src.passes.length} прохода(ов) → ${others.length} клип(ов)`, 'ok', 2200);
}

// ------------------------------------------------------------------------- hot reload шейдеров ----
function mergeParams(old, uniforms) {
  const out = defaultsOf(uniforms);
  for (const u of uniforms) if (u.name in old && typeof old[u.name] === typeof out[u.name] && Array.isArray(old[u.name]) === Array.isArray(out[u.name])) out[u.name] = old[u.name];
  return out;
}

function onShaderUpdated(msg) {
  const name = msg.shader_name;
  const cr = msg.compile_result;
  let used = false;
  for (const p of allPasses()) if (p.shader === name) used = true;
  const known = state.shaderCache.has(name) || used;
  pulseHot(`${name}: ${msg.origin}`);
  loadShaders();                       // список (мог появиться новый файл)
  if (!known) { if (msg.origin !== 'library') toast('Новый шейдер', name, 'info', 2500); return; }
  state.shaderCache.set(name, { compile: cr, source: msg.source });
  const res = previewer.setShader(name, cr);
  for (const p of allPasses()) {
    if (p.shader !== name) continue;
    p.missing = false;
    if (cr.success) p.params = mergeParams(p.params, cr.uniforms);
  }
  refreshPassesUsing(name);
  syncPasses();
  if (cr.success && res.ok) toast(`Шейдер обновлён: ${name}`, `${cr.compile_time_ms.toFixed(0)} мс${cr.cache_hit ? ' (кэш)' : ''}`, 'ok', 1800);
  else toast(`Ошибка в ${name}`, (() => { const e = cr.diagnostics.find(d => d.severity === 'error') || {}; return e.full_message || e.message; })() || 'не скомпилировался', 'err', 4500);
}

function onShaderRemoved(msg) {
  const name = msg.shader_name;
  pulseHot(`${name}: удалён`);
  loadShaders();
  let touched = false;
  for (const p of allPasses()) if (p.shader === name) { p.missing = true; touched = true; }
  if (touched) { renderPasses(); syncPasses(); toast(`Шейдер удалён: ${name}`, 'Проход отключён', 'warn'); }
}

// ============================================================================ клипы и медиатека =====
const VARIANT_LABEL = { colorbars: 'цветные полосы', gradient: 'градиент', checker: 'шахматка', alpha: 'альфа' };

function mediaFromFile(f) {
  return { kind: f.kind, path: f.path, name: f.name, url: f.url, previewUrl: f.previewUrl || f.url, proxied: !!f.proxied, info: f.info };
}
const clipNameOf = m => (m.name || 'Клип').replace(/\.[^.]+$/, '');

/** Кладёт клип с источником ``media`` на слой (по умолчанию — активный, в конец). Правки истории — на вызывающем. */
function addMediaClip(media, { layerId = null, offset = null } = {}) {
  const p = state.project;
  const id = M.registerMedia(p, media);
  return M.addClip(p, { mediaId: id, layerId: layerId || state.activeLayer, offset, name: clipNameOf(p.media[id]) });
}

/** Если на таймлайне только автоматически созданная тест-карта — настоящий файл её заменяет (вместе с её шейдерами). */
function takePlaceholder() {
  const p = state.project;
  const id = state.placeholderId;
  state.placeholderId = null;
  if (!id || p.clips.length !== 1 || p.clips[0].id !== id) return null;
  const old = p.clips[0];
  if (M.mediaOf(p, old)?.kind !== 'testcard') return null;
  const passes = old.passes;
  M.removeClips(p, [id]);
  return passes;
}

async function addTestcard({ quiet = false } = {}) {
  begin();
  const clip = addMediaClip({ kind: 'testcard', variant: state.variant, name: `Тест-карта · ${VARIANT_LABEL[state.variant] || state.variant}`, width: 1280, height: 720, info: { width: 1280, height: 720, fps: 30 } });
  if (quiet) state.placeholderId = clip.id;
  const first = state.project.clips.length === 1;
  state.selection = new Set([clip.id]);
  commit('Тест-карта');
  if (first && timeline) timeline.fit();
  renderSelectionUi();
  return clip;
}

async function fileFromLibrary(path) {
  const r = await fetch(`/api/media/info?path=${encodeURIComponent(path)}`);
  const res = await r.json();
  if (!r.ok) throw new Error(res.detail || 'не удалось прочитать файл');
  const stored = path.split(/[\\/]/).pop();
  const f = { path, name: stored.replace(/^[0-9a-f]{8}_/, ''), stored_name: stored, url: `/uploads/${stored}`, kind: res.kind, info: res, previewUrl: `/uploads/${stored}`, proxied: false };
  if (!res.browser_playable) {
    setBusy('Подготовка предпросмотра…', null);
    try { const px = await API.proxy(path); f.previewUrl = px.url; f.proxied = true; } finally { setBusy(null); }
  }
  return f;
}

async function addLibraryFile(path, { layerId = null, offset = null } = {}) {
  try {
    const f = await fileFromLibrary(path);
    if (f.kind !== 'image' && f.kind !== 'video') throw new Error('этот файл нельзя положить на таймлайн');
    begin();
    const inherited = takePlaceholder();
    const clip = addMediaClip(mediaFromFile(f), { layerId, offset });
    if (inherited) clip.passes = inherited;
    state.selection = new Set([clip.id]);
    const first = state.project.clips.length === 1;
    commit('Клип');
    if (first) timeline.fit();
    renderSelectionUi();
    return clip;
  } catch (e) { abort(); toast('Не удалось добавить клип', e.message, 'err'); return null; }
}

function dropMedia(payload, layerId, t) {
  try { const { path } = JSON.parse(payload); if (path) addLibraryFile(path, { layerId, offset: t }); } catch { /* чужие данные при перетаскивании */ }
}

function addLayer() {
  begin();
  const layer = M.addLayer(state.project);
  state.activeLayer = layer.id;
  commit('Слой');
  timeline.render();
}

// --------------------------------------------------------------------------------- операции правки ----
function splitAtPlayhead() {
  const t = player.time;
  begin();
  const done = M.splitAt(state.project, t, [...state.selection], nextPassId);
  if (!done.length) { abort(); toast('Здесь нечего резать', 'Поставьте плейхед внутрь клипа (не у самого края) и нажмите S.', 'info', 2500); return 0; }
  state.selection = new Set(done.map(d => d.b.id));         // выбираем «правые» половинки: можно сразу резать дальше или удалить
  commit('Разрез');
  renderSelectionUi();
  return done.length;
}

function deleteSelected({ ripple = false } = {}) {
  const ids = [...state.selection];
  if (!ids.length) return 0;
  begin();
  const n = M.removeClips(state.project, ids, { ripple });
  if (!n) { abort(); toast('Слой заблокирован', 'Разблокируйте его, чтобы удалять клипы.', 'warn', 2200); return 0; }
  state.selection = new Set();
  commit('Удаление');
  renderSelectionUi();
  return n;
}

function duplicateSelected() {
  const ids = [...state.selection];
  if (!ids.length) return;
  begin();
  const copies = ids.map(id => M.duplicateClip(state.project, id, nextPassId)).filter(Boolean);
  state.selection = new Set(copies.map(c => c.id));
  commit('Дубликат');
  renderSelectionUi();
}

// ======================================================================= карточки: клип, область, экспорт ====
function renderSelectionUi() {
  renderClipCard();
  renderPasses();
  renderExportScope();
  updateToolbarState();
}

function renderScopeUi() {
  $$('#scopeSeg button').forEach(b => b.classList.toggle('on', b.dataset.scope === state.scope));
  const c = primaryClip();
  const hint = state.scope === 'master'
    ? 'Общие шейдеры применяются один раз — к результату наложения всех слоёв.'
    : c ? `Шейдеры клипа «${c.name}»: применяются только к нему, до наложения слоёв.` : 'Выберите клип на таймлайне, чтобы настроить его шейдеры.';
  $id('scopeHint').textContent = hint;
  const list = chain();
  $id('passCount').textContent = list ? list.length : 0;
  $id('btnCollapseAll').textContent = list && list.length && list.every(p => p.collapsed) ? 'Развернуть всё' : 'Свернуть всё';
  $id('btnChainToAll').hidden = state.scope !== 'clip';
  $id('btnChainToAll').disabled = !c || state.project.clips.length < 2;
}

function renderClipCard() {
  const card = $id('cardClip'), body = $id('clipBody');
  const c = primaryClip();
  card.hidden = !c;
  if (!c) { clear(body); return; }
  const p = state.project;
  const m = mediaOfClip(c);
  const layer = M.layerById(p, c.layer);
  $id('clipBadge').textContent = state.selection.size > 1 ? `выбрано: ${state.selection.size}` : (layer ? layer.name : '');
  if (body.dataset.clip === c.id && document.activeElement && body.contains(document.activeElement)) { syncClipCardValues(c); return; }
  body.dataset.clip = c.id;
  clear(body);

  const name = h('input', { type: 'text', value: c.name, spellcheck: false, maxLength: 60 });
  name.addEventListener('change', () => { begin(); c.name = name.value.trim() || c.name; commit('Имя клипа'); });
  const num = (label, key, val, min, step) => {
    const input = h('input', { type: 'number', min, step, value: +val.toFixed(3) });
    input.dataset.key = key;
    input.addEventListener('change', () => {
      const v = parseFloat(input.value);
      if (!Number.isFinite(v)) { syncClipCardValues(c); return; }
      begin();
      M.setClipTiming(p, c.id, { [key]: key === 'offset' ? Math.max(0, v) : v });
      commit('Время клипа');
    });
    return h('label.field', {}, label, input);
  };
  const scVal = c.scale ?? 1;
  const scRange = h('input', { type: 'range', min: 0.1, max: 4, step: 0.01, value: Math.min(4, Math.max(0.1, scVal)), dataset: { key: 'scaleRange' } });
  const scNum = h('input', { type: 'number', min: M.MIN_SCALE, max: M.MAX_SCALE, step: 0.05, value: +scVal.toFixed(3), dataset: { key: 'scale' } });
  const scReset = h('button.reset-btn', { type: 'button', title: 'Сбросить масштаб (1.0)', dataset: { key: 'scaleReset' } }, '↺');
  let scDragging = false;
  scRange.addEventListener('pointerdown', () => { if (!scDragging) { scDragging = true; begin(); } });
  scRange.addEventListener('input', () => {
    const v = M.setClipScale(p, c.id, parseFloat(scRange.value));
    if (v === null) return;
    if (document.activeElement !== scNum) scNum.value = +v.toFixed(3);
    scReset.classList.toggle('show', Math.abs(v - 1) > 1e-3);
    player.tick(performance.now());
    updateClipTransformOverlay();
  });
  scRange.addEventListener('change', () => { if (scDragging) { scDragging = false; commit('Масштаб клипа'); } });
  scNum.addEventListener('change', () => {
    const v = parseFloat(scNum.value);
    if (!Number.isFinite(v)) { syncClipCardValues(c); return; }
    begin();
    M.setClipScale(p, c.id, v);
    commit('Масштаб клипа');
  });
  scReset.addEventListener('click', () => { begin(); M.setClipScale(p, c.id, 1); commit('Сброс масштаба'); });
  const scField = h('label.field.full', {}, 'Масштаб в canvas', h('div.clip-scale-row', {}, scRange, scNum, scReset));

  const posNum = (axis, val) => {
    const inp = h('input', { type: 'number', min: M.MIN_POS, max: M.MAX_POS, step: 0.01, value: +val.toFixed(3), dataset: { key: axis } });
    inp.addEventListener('change', () => {
      const v = parseFloat(inp.value);
      if (!Number.isFinite(v)) { syncClipCardValues(c); return; }
      begin();
      M.setClipPos(p, c.id, { [axis]: v });
      commit('Позиция клипа');
    });
    return h('label', {}, axis.toUpperCase(), inp);
  };
  const posReset = h('button.reset-btn', { type: 'button', title: 'Сбросить позицию (0, 0)', dataset: { key: 'posReset' } }, '↺');
  posReset.addEventListener('click', () => { begin(); M.setClipPos(p, c.id, { x: 0, y: 0 }); commit('Сброс позиции'); });
  const posField = h('label.field.full', {}, 'Позиция в canvas', h('div.clip-pos-row', {}, posNum('x', c.x ?? 0), posNum('y', c.y ?? 0), posReset));

  const rotVal = c.rotation ?? 0;
  const rotRange = h('input', { type: 'range', min: -180, max: 180, step: 1, value: Math.min(180, Math.max(-180, rotVal)), dataset: { key: 'rotRange' } });
  const rotNum = h('input', { type: 'number', min: M.MIN_ROT, max: M.MAX_ROT, step: 0.5, value: +rotVal.toFixed(2), dataset: { key: 'rotation' } });
  const rotReset = h('button.reset-btn', { type: 'button', title: 'Сбросить поворот (0°)', dataset: { key: 'rotReset' } }, '↺');
  let rotDragging = false;
  rotRange.addEventListener('pointerdown', () => { if (!rotDragging) { rotDragging = true; begin(); } });
  rotRange.addEventListener('input', () => {
    const v = M.setClipRot(p, c.id, parseFloat(rotRange.value));
    if (v === null) return;
    if (document.activeElement !== rotNum) rotNum.value = +v.toFixed(2);
    rotReset.classList.toggle('show', Math.abs(v) > 1e-3);
    player.tick(performance.now());
    updateClipTransformOverlay();
  });
  rotRange.addEventListener('change', () => { if (rotDragging) { rotDragging = false; commit('Поворот клипа'); } });
  rotNum.addEventListener('change', () => {
    const v = parseFloat(rotNum.value);
    if (!Number.isFinite(v)) { syncClipCardValues(c); return; }
    begin();
    M.setClipRot(p, c.id, v);
    commit('Поворот клипа');
  });
  rotReset.addEventListener('click', () => { begin(); M.setClipRot(p, c.id, 0); commit('Сброс поворота'); });
  const rotField = h('label.field.full', {}, 'Поворот, °', h('div.clip-scale-row', {}, rotRange, rotNum, rotReset));

  const on = h('input', { type: 'checkbox', checked: c.enabled });
  on.addEventListener('change', () => { begin(); c.enabled = on.checked; commit('Клип включён'); });
  const grid = h('div.clip-grid', {}, h('label.field.full', {}, 'Название', name), num('Начало, с', 'offset', c.offset, 0, 0.05), num('Длительность, с', 'dur', c.dur, M.MIN_CLIP, 0.05), scField, posField, rotField);
  body.append(grid, h('label.check', { style: { marginTop: '8px' } }, on, 'Клип включён (выключенный не попадает в результат)'));

  const meta = h('div.clip-meta');
  if (m) {
    const i = m.info || {};
    meta.append(h('span.badge.accent', {}, m.kind === 'testcard' ? 'Тест-карта' : KIND_LABEL[m.kind]));
    if (i.width) meta.append(h('span.badge', {}, `${i.width}×${i.height}`));
    if (m.kind === 'video') {
      meta.append(h('span.badge', {}, `${(i.fps || 0).toFixed(2).replace(/\.?0+$/, '')} к/с`), h('span.badge', {}, fmtTime(i.duration_sec)),
        h('span.badge' + (i.has_audio ? '.ok' : ''), {}, i.has_audio ? 'со звуком' : 'без звука'));
    }
    if (i.has_alpha) meta.append(h('span.badge.warn', {}, 'есть прозрачность'));
    if (m.proxied) meta.append(h('span.badge.warn', { title: 'В окне показывается облегчённая копия, экспорт берёт оригинал' }, 'копия для предпросмотра'));
  }
  body.append(meta);
  const note = h('div.clip-note', { dataset: { role: 'src' } });
  body.append(note);
  syncClipCardValues(c);
}

function syncClipCardValues(c) {
  const body = $id('clipBody');
  for (const input of $$('input[type=number][data-key]', body)) {
    if (document.activeElement === input) continue;
    const k = input.dataset.key;
    const v = k === 'offset' ? c.offset : k === 'scale' ? (c.scale ?? 1) : k === 'x' ? (c.x ?? 0) : k === 'y' ? (c.y ?? 0) : k === 'rotation' ? (c.rotation ?? 0) : c.dur;
    input.value = +v.toFixed(k === 'rotation' ? 2 : 3);
  }
  const sc = c.scale ?? 1, px = c.x ?? 0, py = c.y ?? 0, rot = c.rotation ?? 0;
  const rng = $('input[data-key="scaleRange"]', body);
  if (rng && document.activeElement !== rng) rng.value = Math.min(4, Math.max(0.1, sc));
  const rst = $('[data-key="scaleReset"]', body);
  if (rst) rst.classList.toggle('show', Math.abs(sc - 1) > 1e-3);
  const prst = $('[data-key="posReset"]', body);
  if (prst) prst.classList.toggle('show', Math.abs(px) > 1e-3 || Math.abs(py) > 1e-3);
  const rrng = $('input[data-key="rotRange"]', body);
  if (rrng && document.activeElement !== rrng) rrng.value = Math.min(180, Math.max(-180, rot));
  const rrst = $('[data-key="rotReset"]', body);
  if (rrst) rrst.classList.toggle('show', Math.abs(rot) > 1e-3);
  updateClipTransformOverlay();
  const m = mediaOfClip(c);
  const note = $('[data-role="src"]', body);
  if (note) {
    note.textContent = m && m.kind === 'video'
      ? `Из файла: ${fmtClock(c.start, 2)} → ${fmtClock(c.start + c.dur, 2)} (всего ${fmtClock(M.mediaDuration(m), 1)}). Края можно тянуть на таймлайне.`
      : 'Длительность можно менять: потяните правый край клипа или введите число.';
  }
}

function effectiveScope() {
  const n = M.renderedClips(state.project).length;
  const s = state.exp.scope;
  if (s === 'selected' && primaryClip()) return 'selected';
  if (s === 'each' && n > 1) return 'each';
  return 'all';
}

function renderExportScope() {
  const box = $id('exportScope');
  clear(box);
  const p = state.project;
  const n = M.renderedClips(p).length;
  const sel = primaryClip();
  const cur = effectiveScope();
  const dur = M.totalDuration(p);
  const opts = [
    ['all', 'Весь таймлайн — одним файлом', `${p.layers.length > 1 ? `слоёв: ${p.layers.length} · ` : ''}клипов: ${n} · ${fmtClock(dur, 1)}`, n > 0],
    ['each', 'Каждый клип — отдельным файлом', n > 1 ? `${n} файл(ов), у каждого своя цепочка шейдеров` : 'нужно хотя бы два клипа', n > 1],
    ['selected', 'Только выбранный клип', sel ? `«${sel.name}»` : 'выберите клип на таймлайне', !!sel],
  ];
  const wrap = h('div.exp-scope');
  for (const [id, title, sub, enabled] of opts) {
    const r = h('input', { type: 'radio', name: 'expScope', value: id, checked: id === cur, disabled: !enabled });
    r.addEventListener('change', () => { state.exp.scope = id; renderExportScope(); renderExportOpts(); refreshSpecJson(); saveSession(); });
    wrap.append(h('label', { class: `${id === cur ? 'on' : ''} ${enabled ? '' : 'off'}` }, r, h('span', {}, title, h('small', {}, sub))));
  }
  box.append(wrap);
}

// ============================================================================ транспорт и таймлайн ====
function onPlayerTime(t) { if (timeline) timeline.setPlayhead(t, { follow: player.playing }); updateClipTransformOverlay(); }

function onPlayerState(s) {
  setIcon($id('btnPlay'), s.playing ? 'pause' : 'play');
  setIcon($id('btnMute'), s.muted ? 'mute' : 'volume');
  $id('btnMute').classList.toggle('on', s.muted);
  $id('btnLoop').classList.toggle('on', s.loop);
  setBanner('loading', 'info', s.loading ? 'Загрузка клипов для предпросмотра…' : null);
}

function updateTransport() {
  if (!player) return;
  const total = M.totalDuration(state.project);
  $id('timeLabel').textContent = `${fmtClock(player.time, 2)} / ${fmtClock(total, 1)}`;
  const fmt = currentFormat();
  if (fmt && fmt.category === 'image') updateSummary();        // в сводке для кадра указан момент под плейхедом
  updateStatsLabel();
}

function updateToolbarState() {
  if (!player) return;
  const p = state.project;
  const hasSel = state.selection.size > 0;
  const under = M.activeClips(p, player.time).some(a => !a.layer.locked && (a.local >= M.MIN_CLIP && a.clip.dur - a.local >= M.MIN_CLIP));
  $id('btnSplit').disabled = !under;
  $id('btnDelete').disabled = !hasSel;
  $id('btnRippleDelete').disabled = !hasSel;
  $id('btnDuplicate').disabled = !hasSel;
  $id('btnUndo').disabled = !state.history.undo.length;
  $id('btnRedo').disabled = !state.history.redo.length;
  $id('btnSnapTl').classList.toggle('on', !!timeline && timeline.snap);
}

// масштаб: ползунок 0–100 ↔ 4…400 пикселей в секунду (логарифмически)
const ppsFromSlider = v => 4 * Math.pow(100, v / 100);
const sliderFromPps = pps => Math.round(100 * Math.log(pps / 4) / Math.log(100));
function syncZoomSlider() { const z = $id('tlZoom'); if (document.activeElement !== z) z.value = clampNum(sliderFromPps(state.tl.pps), 0, 100); }
const clampNum = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

function applyTimelineHeight() {
  const max = Math.max(TL_MIN_H, Math.round(($('.col-center')?.clientHeight || 700) * 0.7));
  state.tl.height = clampNum(state.tl.height, TL_MIN_H, max);
  $('.col-center').style.setProperty('--tl-h', `${state.tl.height}px`);
  layoutCanvas();
}

function bindResizer() {
  const bar = $id('tlResizer');
  bar.addEventListener('pointerdown', e => {
    e.preventDefault();
    bar.setPointerCapture(e.pointerId);
    bar.classList.add('drag');
    const y0 = e.clientY, h0 = state.tl.height;
    const move = ev => { state.tl.height = h0 + (y0 - ev.clientY); applyTimelineHeight(); };
    const up = () => { bar.classList.remove('drag'); bar.removeEventListener('pointermove', move); bar.removeEventListener('pointerup', up); saveSession(); };
    bar.addEventListener('pointermove', move);
    bar.addEventListener('pointerup', up);
  });
}

// ================================================================================= загрузка файлов ====
function setBusy(text, progress = null) {
  const bar = $id('uploadProgress');
  bar.hidden = text === null;
  bar.classList.toggle('indeterminate', progress === null);
  bar.firstElementChild.style.width = progress === null ? '' : `${Math.round(progress * 100)}%`;
  state.busy = text;
}

async function handleFiles(files) {
  const media = [], shaders = [], pipelines = [], unknown = [];
  for (const f of files) {
    const k = classifyFile(f);
    (k === 'image' || k === 'video' ? media : k === 'shader' ? shaders : k === 'pipeline' ? pipelines : unknown).push(f);
  }
  for (const f of shaders) {
    try {
      const res = await API.uploadShader(f);
      for (const s of res.saved) { await loadShaders(); await addPassToChain(s.name); toast('Шейдер добавлен в конвейер', s.name, 'ok', 2500); }
      for (const er of res.errors) toast('Шейдер не принят', er, 'err');
    } catch (e) { toast(`Шейдер «${f.name}»`, e.message, 'err'); }
  }
  for (const f of pipelines) {
    try { await applySpec(JSON.parse(await f.text())); toast('Пайплайн загружен', f.name, 'ok', 2500); }
    catch (e) { toast(`Пайплайн «${f.name}»`, `некорректный JSON: ${e.message}`, 'err'); }
  }
  const candidates = [...media, ...unknown];
  if (!candidates.length) return;
  const added = [];
  let inherited = null, firstEver = false;
  begin();
  try {
    for (let i = 0; i < candidates.length; i++) {
      const file = candidates[i];
      const label = candidates.length > 1 ? `Загрузка ${i + 1}/${candidates.length}: ${file.name}` : `Загрузка ${file.name}`;
      setBusy(label, 0);
      try {
        const f = await uploadMedia(file, { onProgress: p => setBusy(label, p), onStatus: st => st === 'proxy' && setBusy('Подготовка предпросмотра…', null) });
        const guess = classifyFile(file);
        if (guess !== 'unknown' && guess !== f.kind) toast('Тип определён по содержимому', `«${file.name}» — это ${KIND_LABEL[f.kind].toLowerCase()}`, 'info', 3500);
        if (f.proxyError) setMedia(`Не удалось подготовить предпросмотр: ${f.proxyError}`, 'err');
        if (!added.length) { firstEver = state.project.clips.length === 0 || !!state.placeholderId; inherited = takePlaceholder(); }
        const clip = addMediaClip(mediaFromFile(f));
        if (inherited && !added.length) clip.passes = inherited;
        added.push(clip);
      } catch (e) { toast(`Не удалось загрузить «${file.name}»`, e.message, 'err', 6000); }
    }
  } finally { setBusy(null); }
  if (!added.length) { abort(); return; }
  state.selection = new Set([added[added.length - 1].id]);
  if (firstEver) state.exp.userPickedFormat = false;
  commit('Клипы');
  if (firstEver && timeline) timeline.fit();
  applyDefaultFormat();
  renderSelectionUi();
  refreshLibrary();
  toast(added.length > 1 ? `Добавлено клипов: ${added.length}` : 'Клип добавлен', added.map(c => c.name).join(', '), 'ok', 3000);
}

async function refreshLibrary() {
  try {
    const { files } = await fetch('/api/media/list').then(r => r.json());
    state.library = files.filter(x => x.kind === 'image' || x.kind === 'video');
  } catch { return; }
  renderLibrary();
}

function renderLibrary() {
  const host = $id('mediaList');
  clear(host);
  $id('mediaCount').textContent = state.library.length;
  for (const f of state.library) {
    const thumb = h('div.media-thumb', { style: { backgroundImage: `url("/api/media/filmstrip?path=${encodeURIComponent(f.path)}&count=1&height=34")` } });
    const add = h('button.btn.xs', { type: 'button', title: 'Добавить на активный слой в конец', html: iconSvg('plus', 13) });
    add.addEventListener('click', () => addLibraryFile(f.path));
    const item = h('div.media-item', { draggable: true, title: `${f.name}\nПеретащите на слой таймлайна или нажмите «+»` }, thumb,
      h('div', {}, h('div.media-name', {}, f.name), h('div.media-meta', {}, `${KIND_LABEL[f.kind]} · ${fmtBytes(f.size_bytes)}`)), add);
    item.addEventListener('dragstart', e => { e.dataTransfer.setData('text/x-jclarity-media', JSON.stringify({ path: f.path })); e.dataTransfer.effectAllowed = 'copy'; });
    host.append(item);
  }
}

// ============================================================================== баннеры и ошибки =====
const banners = new Map();
function setBanner(key, kind, text, action) {
  if (!text) banners.delete(key); else banners.set(key, { kind, text, action });
  const host = $id('banners'); clear(host);
  for (const [, b] of banners) {
    const el = h(`div.banner.${b.kind}`, {}, b.text);
    if (b.action) el.append(' ', h('a', { href: b.action.href }, b.action.label));
    host.append(el);
  }
}
function setMedia(text, kind = 'info') { state.mediaMsg = text; state.mediaKind = text ? kind : null; setBanner('media', kind, text); }
function updateBanners() {
  const bad = [];
  for (const p of allPasses()) if (p.enabled && passState(p).kind === 'err') bad.push(p);
  if (!bad.length) { setBanner('passes', 'err', null); return; }
  const p = bad[0], st = passState(p);
  const first = st.diags[0];
  setBanner('passes', 'err', `Шейдер «${p.shader}»: ${first ? (first.line ? `строка ${first.line}: ` : '') + (first.full_message || first.message) : st.msg}${bad.length > 1 ? ` (+ ещё ${bad.length - 1})` : ''}.`,
    p.missing ? null : { href: `/sandbox?shader=${encodeURIComponent(p.shader)}`, label: 'Исправить →' });
}

// ===================================================================================== предпросмотр =====
/** «N к/с · размер · проходов». Частота кадров известна только пока идёт отрисовка; в статичной сцене остаётся «—». */
function updateStatsLabel() {
  if (!previewer) return;
  const fps = previewer.currentFps();
  const text = `${fps === null ? '—' : fps} к/с · ${previewer.size.w}×${previewer.size.h} · проходов: ${previewer.activePasses ?? 0}`;
  const el = $id('fpsLabel');
  if (el.textContent !== text) el.textContent = text;
}
function onStats() { updateStatsLabel(); }
function onInspect(v) {
  const box = $id('inspector');
  const [r, g, b, a] = v.rgba;
  clear(box);
  box.append(h('div', {}, h('span.sw', { style: { background: `rgba(${r},${g},${b},${a / 255})` } }), `x=${v.x}  y=${v.y}`),
    h('div', {}, `uv = ${v.uv[0].toFixed(4)}, ${v.uv[1].toFixed(4)}`),
    h('div', {}, `RGBA = ${r}, ${g}, ${b}, ${a}`),
    h('div', {}, `float = ${(r / 255).toFixed(3)}, ${(g / 255).toFixed(3)}, ${(b / 255).toFixed(3)}, ${(a / 255).toFixed(3)}`));
}

function layoutCanvas() {
  if (!previewer) return;
  const vp = $id('viewport'), cv = $id('glCanvas');
  const w = previewer.size.w, h2 = previewer.size.h;
  const k = previewer.previewScale || 1;
  let scale;
  if (state.zoom === 'fit') scale = Math.min((vp.clientWidth - 24) / w, (vp.clientHeight - 24) / h2, 8);
  else scale = (parseFloat(state.zoom) || 1) / k;
  scale = Math.max(0.02, scale);
  cv.style.width = `${Math.round(w * scale)}px`;
  cv.style.height = `${Math.round(h2 * scale)}px`;
  vp.classList.toggle('zoomed', state.zoom !== 'fit');
  updateClipTransformOverlay();
}

function clipVisibleAtPlayhead(c) {
  if (!c || !player) return false;
  const layer = M.layerById(state.project, c.layer);
  if (!c.enabled || !layer || !layer.visible) return false;
  const t = player.time;
  return t >= c.offset - 1e-6 && t < M.clipEnd(c) - 1e-6;
}

function updateClipTransformOverlay() {
  const wrap = $id('clipTransform'), box = $id('clipBox'), tag = $id('clipScaleTag');
  if (!wrap || !box || !previewer) return;
  const c = primaryClip();
  if (!c || !clipVisibleAtPlayhead(c) || state.view === 'split' || state.inspect) {
    wrap.hidden = true;
    return;
  }
  const m = mediaOfClip(c);
  if (!m) { wrap.hidden = true; return; }
  const cw = previewer.size.w || 1280, ch = previewer.size.h || 720;
  const i = m.info || {};
  const sw = m.kind === 'testcard' ? (m.width || 1280) : (i.width || 1280);
  const sh = m.kind === 'testcard' ? (m.height || 720) : (i.height || 720);
  const ca = cw / ch, sa = sw / Math.max(1, sh);
  let sx = 1, sy = 1;
  if (Math.abs(sa - ca) > 1e-4) { if (sa > ca) sy = ca / sa; else sx = sa / ca; }
  const sc = c.scale ?? 1, px = c.x ?? 0, py = c.y ?? 0, rot = c.rotation ?? 0;
  sx *= sc; sy *= sc;
  box.style.left = `${((1 - sx) / 2 + px) * 100}%`;
  box.style.top = `${((1 - sy) / 2 + py) * 100}%`;
  box.style.width = `${sx * 100}%`;
  box.style.height = `${sy * 100}%`;
  box.style.transform = `rotate(${rot}deg)`;
  if (tag) {
    const parts = [`${Math.round(sc * 100)}%`];
    if (Math.abs(rot) > 0.05) parts.push(`${Math.round(rot)}°`);
    if (Math.abs(px) > 1e-3 || Math.abs(py) > 1e-3) parts.push(`X:${px.toFixed(2)} Y:${py.toFixed(2)}`);
    tag.textContent = parts.join(' · ');
  }
  wrap.hidden = false;
}

function canvasPoint(e) {
  const cv = $id('glCanvas'), r = cv.getBoundingClientRect();
  return { x: ((e.clientX - r.left) / r.width) * cv.width, y: (1 - (e.clientY - r.top) / r.height) * cv.height, u: (e.clientX - r.left) / r.width };
}

function setView(mode) {
  state.view = mode;
  previewer.setViewMode(mode);
  $$('#viewSeg button').forEach(b => b.classList.toggle('on', b.dataset.mode === mode));
  $id('glCanvas').style.cursor = mode === 'split' ? 'col-resize' : state.inspect ? 'crosshair' : 'default';
  updateClipTransformOverlay();
  saveSession();
}

// ======================================================================================== экспорт =====
const currentFormat = () => state.formats.find(f => f.id === state.exp.format);

/** Размеры источника, от которого считается размер результата: выбранный клип или опорный (самый ранний). */
function referenceDims() {
  const scope = effectiveScope();
  const ref = scope === 'selected' ? primaryClip() : M.referenceClip(state.project);
  const m = mediaOfClip(ref);
  if (!m) return { w: 1280, h: 720, fps: 30 };
  const i = m.info || {};
  return { w: m.kind === 'testcard' ? (m.width || 1280) : (i.width || 1280), h: m.kind === 'testcard' ? (m.height || 720) : (i.height || 720), fps: i.fps || 30 };
}

function outputSize() {
  const { w: bw, h: bh } = referenceDims();
  const e = state.exp;
  let w = bw, h2 = bh;
  if (e.sizeMode === 'scale') { w = Math.round(bw * e.scale); h2 = Math.round(bh * e.scale); }
  else if (e.sizeMode === 'custom') {
    if (e.width && e.height) { w = e.width; h2 = e.height; }
    else if (e.width) { w = e.width; h2 = Math.round(bh * e.width / bw); }
    else if (e.height) { h2 = e.height; w = Math.round(bw * e.height / bh); }
  }
  const fmt = currentFormat();
  if (fmt && (fmt.even_dims || fmt.category === 'video')) { w += w % 2; h2 += h2 % 2; }
  return { w, h: h2, bw, bh };
}

function renderFormats() {
  const host = $id('formatGrid'); clear(host);
  if (!state.formats.length) return;
  for (const [cat, label] of FORMAT_GROUPS) {
    const items = state.formats.filter(f => f.category === cat);
    if (!items.length) continue;
    const row = h('div.fmt-chips');
    for (const f of items) {
      const b = h('button.fmt-chip', { type: 'button', disabled: !f.available, title: f.available ? f.description : `Недоступно: ${f.unavailable_reason}`, class: f.id === state.exp.format ? 'on' : '' },
        f.label, h('small', {}, f.extension));
      b.addEventListener('click', () => { state.exp.format = f.id; state.exp.userPickedFormat = true; renderFormats(); saveSession(); refreshSpecJson(); });
      row.append(b);
    }
    host.append(h('div.fmt-group', {}, h('div.gl', {}, label), row));
  }
  renderExportOpts();
}

/** Формат по умолчанию: ролик/анимация, если на таймлайне видео или несколько клипов; иначе PNG. Выбор пользователя не трогаем. */
function applyDefaultFormat() {
  const e = state.exp;
  const clips = M.renderedClips(state.project);
  const motion = clips.some(c => M.isVideo(mediaOfClip(c))) || clips.length > 1;
  const klass = motion ? 'motion' : 'still';
  if (state.kindClass && state.kindClass !== klass) e.userPickedFormat = false;
  state.kindClass = klass;
  let changed = false;
  if (!e.userPickedFormat) {
    const want = motion ? 'mp4' : 'png';
    const f = state.formats.find(x => x.id === want && x.available) || state.formats.find(x => x.available && x.category === (want === 'mp4' ? 'video' : 'image'));
    if (f && f.id !== e.format) { e.format = f.id; changed = true; }
  }
  const ref = M.referenceClip(state.project);
  const m = mediaOfClip(ref);
  if (m && m.kind !== 'testcard' && e.name === DEFAULT_EXPORT.name && !state.nameTouched) {
    e.name = `${(m.name || 'render').replace(/\.[^.]+$/, '')}_jclarity`;
    $id('outName').value = e.name;
  }
  const key = `${e.format}|${klass}|${anyAudio()}|${effectiveScope()}`;
  if (changed || key !== state.optsKey) { state.optsKey = key; renderFormats(); }
}

const anyAudio = () => M.renderedClips(state.project).some(c => M.hasAudio(mediaOfClip(c)));

function numField(label, value, onInput, { min, max, step = 'any', placeholder = '', hint } = {}) {
  const input = h('input', { type: 'number', min, max, step, value: value ?? '', placeholder });
  input.addEventListener('input', () => onInput(input.value === '' ? null : parseFloat(input.value)));
  return h('label.field', {}, label, input, hint ? h('span.hint', {}, hint) : null);
}

function renderExportOpts() {
  const host = $id('exportOpts'); clear(host);
  const e = state.exp, fmt = currentFormat();
  if (!fmt) return;
  const isMotion = fmt.category !== 'image';
  const upd = () => { updateSummary(); refreshSpecJson(); saveSession(); };
  const ref = referenceDims();

  if (!isMotion) {
    host.append(h('div.hint', {}, effectiveScope() === 'each'
      ? 'Сохранится по одному кадру с начала каждого клипа.'
      : 'Сохранится кадр под плейхедом — выберите нужный момент на таймлайне.'));
  } else {
    const videoFps = M.renderedClips(state.project).some(c => M.isVideo(mediaOfClip(c)));
    host.append(numField('Частота кадров', e.fps, v => { e.fps = v; upd(); }, { min: 1, max: 240, placeholder: videoFps ? `как в источнике (${(ref.fps || 30).toFixed(2).replace(/\.?0+$/, '')})` : 'авто (30)' }));
  }
  if (fmt.options.includes('crf')) {
    const val = h('b', {}, e.crf);
    const range = h('input', { type: 'range', min: 0, max: 40, step: 1, value: e.crf });
    range.addEventListener('input', () => { e.crf = +range.value; val.textContent = e.crf; upd(); });
    host.append(h('label.field', {}, h('span', {}, 'Качество CRF: ', val, '  ', h('span.muted', {}, '(меньше — лучше и крупнее файл)')), range));
  }
  if (fmt.options.includes('preset')) {
    const sel = h('select', {}, ...['ultrafast', 'veryfast', 'fast', 'medium', 'slow', 'veryslow'].map(p => h('option', { value: p, selected: p === e.preset }, { ultrafast: 'ultrafast — самое быстрое', veryfast: 'veryfast', fast: 'fast', medium: 'medium — баланс', slow: 'slow', veryslow: 'veryslow — самое компактное' }[p])));
    sel.addEventListener('change', () => { e.preset = sel.value; upd(); });
    host.append(h('label.field', {}, 'Скорость кодирования', sel));
  }
  if (fmt.options.includes('quality')) {
    const val = h('b', {}, e.quality);
    const range = h('input', { type: 'range', min: 1, max: 100, step: 1, value: e.quality });
    range.addEventListener('input', () => { e.quality = +range.value; val.textContent = e.quality; upd(); });
    host.append(h('label.field', {}, h('span', {}, 'Качество: ', val, '%'), range));
  }
  if (fmt.options.includes('lossless')) {
    const cb = h('input', { type: 'checkbox', checked: e.lossless });
    cb.addEventListener('change', () => { e.lossless = cb.checked; upd(); });
    host.append(h('label.check', {}, cb, 'Без потерь (lossless)'));
  }
  if (fmt.options.includes('loop')) host.append(numField('Повторов (0 — бесконечно)', e.loop, v => { e.loop = Math.max(0, Math.round(v ?? 0)); upd(); }, { min: 0, step: 1 }));
  if (fmt.audio && anyAudio() && isMotion) {
    const cb = h('input', { type: 'checkbox', checked: e.audio });
    cb.addEventListener('change', () => { e.audio = cb.checked; upd(); });
    host.append(h('label.check', {}, cb, 'Сохранить звук клипов (звук слоёв складывается)'));
  }

  // размер
  const sizeSel = h('select', {}, ...[['orig', 'Как в первом клипе'], ['scale', 'Масштаб…'], ['custom', 'Свой размер…']].map(([v, t]) => h('option', { value: v, selected: v === e.sizeMode }, t)));
  sizeSel.addEventListener('change', () => { e.sizeMode = sizeSel.value; renderExportOpts(); upd(); });
  host.append(h('label.field', {}, 'Размер', sizeSel));
  if (e.sizeMode === 'scale') {
    const sc = h('select', {}, ...[[0.25, '25%'], [0.5, '50%'], [0.75, '75%'], [1, '100%'], [1.5, '150%'], [2, '200%'], [4, '400%']].map(([v, t]) => h('option', { value: v, selected: v === e.scale }, t)));
    sc.addEventListener('change', () => { e.scale = parseFloat(sc.value); upd(); });
    host.append(sc);
  } else if (e.sizeMode === 'custom') {
    host.append(h('div.grid2', {}, numField('Ширина, px', e.width, v => { e.width = v; upd(); }, { min: 16, max: 16384, step: 1, placeholder: 'авто' }),
      numField('Высота, px', e.height, v => { e.height = v; upd(); }, { min: 16, max: 16384, step: 1, placeholder: 'авто' })));
    host.append(h('div.hint', {}, 'Заполните одно поле — второе подберётся по пропорциям. Клипы другого формата вписываются с чёрными полями.'));
  }
  if (!fmt.alpha) {
    const c = h('input', { type: 'color', value: e.background });
    c.addEventListener('input', () => { e.background = c.value; upd(); });
    host.append(h('label.field', {}, 'Фон под прозрачные места и пропуски (формат без альфа-канала)', h('div.row', {}, c, h('span.mono.small.muted', {}, e.background))));
  }
  updateSummary();
}

function updateSummary() {
  const e = state.exp, fmt = currentFormat();
  if (!fmt) return;
  const scope = effectiveScope();
  const p = state.project;
  const { w, h: hh } = outputSize();
  const bits = [`${fmt.label}`, scope === 'each' ? 'размер каждого клипа' : `${w}×${hh}`];
  const rendered = M.renderedClips(p);
  if (fmt.category !== 'image') {
    const fps = e.fps || referenceDims().fps || 30;
    const dur = scope === 'selected' ? (primaryClip()?.dur || 0) : scope === 'each' ? rendered.reduce((s, c) => s + c.dur, 0) : M.totalDuration(p);
    bits.push(`${(+fps).toFixed(+fps % 1 ? 2 : 0)} к/с`, `≈ ${Math.max(1, Math.round(dur * fps))} кадров`);
    if (scope === 'each') bits.push(`файлов: ${rendered.length}`);
  } else bits.push(scope === 'each' ? `кадров: ${rendered.length}` : `кадр ${fmtClock(player ? player.time : 0, 2)}`);
  $id('outSummary').textContent = bits.join(' · ') + (e.userPickedFormat ? '' : '  (формат выбран автоматически)');
}

function exportBlock(scope) {
  const e = state.exp, fmt = currentFormat();
  const size = e.sizeMode === 'custom' ? { width: e.width || null, height: e.height || null } : { width: null, height: null };
  const x = {
    format: e.format, output_name: e.name || 'jclarity_render', fps: e.fps || null, preserve_audio: e.audio,
    quality_crf: e.crf, quality: e.quality, preset: e.preset, ...size, scale: e.sizeMode === 'scale' ? e.scale : 1,
    loop: e.loop, lossless: e.lossless, background: e.background, overwrite: e.overwrite,
    timeline_mode: scope === 'each' ? 'separate' : 'joined',
  };
  if (fmt && fmt.category === 'image' && scope !== 'each') {
    const clip = scope === 'selected' ? primaryClip() : null;
    const t = clip ? Math.min(Math.max(0, player.time - clip.offset), Math.max(0, clip.dur - 0.001)) : player.time;
    x.frame_at_sec = Math.round(t * 1000) / 1000;
  }
  return x;
}

/** Спецификация конвейера (тот же формат принимают REST и MCP). Из студии она всегда в виде таймлайна со слоями. */
function buildSpec({ scope = null } = {}) {
  const p = state.project;
  const sc = scope || effectiveScope();
  const parts = sc === 'selected' && primaryClip() ? M.toSpecParts(p, { fps: state.exp.fps, only: primaryClip().id }) : M.toSpecParts(p, { fps: state.exp.fps });
  return { name: 'studio_pipeline', layers: parts.layers, clips: parts.clips, passes: M.passesToSpec(p.masterPasses), export: exportBlock(sc) };
}

const refreshSpecJson = () => {
  const ta = $id('specJson');
  if (player && document.activeElement !== ta) ta.value = JSON.stringify(buildSpec(), null, 2);
};
const debouncedSpec = debounce(() => { refreshSpecJson(); saveSession(); }, 200);

// ------------------------------------------------------------------------ загрузка спецификации ----
async function mediaFromInput(inp, listCache) {
  if (inp.kind === 'procedural' || !inp.path) {
    const v = inp.test_pattern || 'colorbars', w = inp.width || 1280, h2 = inp.height || 720;
    return { kind: 'testcard', variant: v, name: `Тест-карта · ${VARIANT_LABEL[v] || v}`, width: w, height: h2, info: { width: w, height: h2, fps: inp.fps || 30 } };
  }
  const base = inp.path.split(/[\\/]/).pop();
  if (!listCache.files) listCache.files = (await fetch('/api/media/list').then(r => r.json())).files;
  const found = listCache.files.find(f => f.stored_name === base || f.path === inp.path);
  if (!found) return null;
  return mediaFromFile(await fileFromLibrary(found.path));
}

async function passesFromSpec(list) {
  const out = [];
  for (const sp of list || []) {
    if (!sp.shader_name) { toast('Проход пропущен', 'Встроенные шейдеры (source) не поддерживаются в окне — сохраните их как файл.', 'warn'); continue; }
    let entry;
    try { entry = await ensureShader(sp.shader_name); } catch { toast('Шейдер не найден', sp.shader_name, 'warn'); continue; }
    out.push({ id: nextPassId(), shader: sp.shader_name, enabled: sp.enabled !== false, params: { ...defaultsOf(entry.compile.uniforms), ...(sp.params || {}) }, collapsed: out.length > 2, missing: false });
  }
  return out;
}

/** Собирает проект из спецификации: таймлайн (clips/layers) или классический вид (input + passes → один клип). */
async function loadProjectFromSpec(spec) {
  begin();
  const proj = M.createProject();
  if (Array.isArray(spec.layers) && spec.layers.length) {
    proj.layers = [];
    for (const l of spec.layers) proj.layers.push({ id: l.id, name: l.name || '', visible: l.visible !== false, muted: !!l.muted, opacity: l.opacity ?? 1, blend: M.BLEND_MODES.includes(l.blend) ? l.blend : 'normal', locked: !!l.locked });
  }
  const timelineForm = Array.isArray(spec.clips) && spec.clips.length > 0;
  const specClips = timelineForm ? spec.clips : [{ id: 'clip_1', name: '', input: spec.input || {}, passes: spec.passes || [] }];
  const cursor = {}, used = new Set(), cache = {};
  for (const sc of specClips) {
    const inp = sc.input || {};
    let media;
    try { media = await mediaFromInput(inp, cache); } catch (e) { toast('Не удалось открыть источник', e.message, 'warn', 5000); continue; }
    if (!media) { toast('Входной файл вне workspace/uploads', `«${(inp.path || '').split(/[\\/]/).pop()}»: предпросмотр недоступен, клип пропущен.`, 'warn', 5000); continue; }
    const mid = M.registerMedia(proj, media);
    const m = proj.media[mid];
    const layerId = sc.layer && proj.layers.some(l => l.id === sc.layer) ? sc.layer : proj.layers[0].id;
    const start = inp.start_sec || 0;
    let dur;
    if (m.kind === 'video') {
      const total = (m.info && m.info.duration_sec) || 0;
      const end = inp.end_sec ? Math.min(inp.end_sec, total || inp.end_sec) : total;
      dur = Math.max(M.MIN_CLIP, end - start);
    } else dur = inp.duration_sec || M.STILL_SECONDS;
    const offset = sc.offset_sec ?? (cursor[layerId] || 0);
    cursor[layerId] = offset + dur;
    let id = typeof sc.id === 'string' && /^[\w-]+$/.test(sc.id) && !used.has(sc.id) ? sc.id : `clip_${proj.seq.clip++}`;
    used.add(id);
    proj.clips.push({ id, layer: layerId, name: sc.name || clipNameOf(m), enabled: sc.enabled !== false, media: mid, offset, start, dur, scale: M.clampScale(sc.scale ?? 1), x: M.clampPos(sc.x ?? 0), y: M.clampPos(sc.y ?? 0), rotation: M.clampRot(sc.rotation ?? 0), passes: await passesFromSpec(sc.passes) });
  }
  proj.masterPasses = timelineForm ? await passesFromSpec(spec.passes) : [];
  state.project = M.normalizeProject(proj);
  syncPassCounter();
  state.selection = new Set(state.project.clips.length ? [state.project.clips[0].id] : []);
  state.activeLayer = state.project.clips.length ? state.project.clips[0].layer : state.project.layers[0].id;
  state.placeholderId = null;
  state.exp.userPickedFormat = !!(spec.export && spec.export.format);
  if (!state.project.clips.length) await addTestcard({ quiet: true });
  commit('Проект');
  timeline.fit();
  player.seek(0);
  renderSelectionUi();
}

/** Пресет без таймлайна: заменяет цепочку, которую сейчас редактируют (клип или общую). */
async function applyChainFromSpec(spec) {
  if (!state.project.clips.length) await addTestcard({ quiet: true });
  if (state.scope === 'clip' && !primaryClip()) host.select([state.project.clips[0].id]);
  const list = chain();
  const passes = await passesFromSpec(spec.passes);
  begin();
  list.splice(0, list.length, ...passes);
  commit('Пресет');
  renderPasses();
}

function applyExportFromSpec(x) {
  if (!x) return;
  const e = state.exp;
  if (x.format) { e.format = x.format; e.userPickedFormat = true; }
  if (x.output_name) { e.name = x.output_name; state.nameTouched = true; }
  if ('fps' in x) e.fps = x.fps;
  for (const [k, t] of [['quality_crf', 'crf'], ['quality', 'quality'], ['preset', 'preset'], ['loop', 'loop'], ['lossless', 'lossless'], ['background', 'background'], ['overwrite', 'overwrite'], ['preserve_audio', 'audio']]) if (k in x) e[t] = x[k];
  if (x.width || x.height) { e.sizeMode = 'custom'; e.width = x.width || null; e.height = x.height || null; }
  else if (x.scale && x.scale !== 1) { e.sizeMode = 'scale'; e.scale = x.scale; }
  if (x.timeline_mode === 'separate') e.scope = 'each'; else if (x.timeline_mode === 'joined' && e.scope === 'each') e.scope = 'all';
  $id('outName').value = e.name; $id('optOverwrite').checked = !!e.overwrite;
}

/** Применяет спецификацию. По умолчанию заменяет проект; ``target: 'chain'`` — только шейдеры в текущую цепочку (пресеты). */
async function applySpec(spec, { target = 'project' } = {}) {
  if (!spec || typeof spec !== 'object') throw new Error('ожидался объект JSON');
  if (target === 'chain' && !(Array.isArray(spec.clips) && spec.clips.length)) await applyChainFromSpec(spec);
  else await loadProjectFromSpec(spec);
  applyExportFromSpec(spec.export);
  renderFormats();
  renderExportScope();
  afterChange({ structure: false });
}

// -------------------------------------------------------------------------------------- задания -----
async function runExport() {
  if (state.job && !['done', 'error', 'cancelled'].includes(state.job.status)) return;
  clear($id('jobErrors'));
  const rendered = M.renderedClips(state.project);
  if (!rendered.length) { toast('Нечего экспортировать', 'На таймлайне нет включённых клипов на видимых слоях.', 'warn', 4000); return; }
  const broken = [...rendered.flatMap(c => c.passes), ...state.project.masterPasses].some(p => p.enabled && !p.missing && passState(p).kind === 'err');
  if (broken && !confirm('В конвейере есть шейдеры с ошибками — они не будут применены. Всё равно запустить?')) return;
  const spec = buildSpec();
  try {
    state.job = await API.createJob(spec);
  } catch (e) {
    showJobErrors(e.detail && e.detail.errors ? e.detail.errors : [e.message]);
    toast('Не удалось запустить', e.message, 'err', 6000);
    return;
  }
  state.freshOutput = null;
  $id('jobBox').hidden = false; $id('btnRun').disabled = true;
  onJobUpdate(state.job);
  pollJob(state.job.id);
}

function pollJob(id) {
  const tick = async () => {
    if (!state.job || state.job.id !== id || ['done', 'error', 'cancelled'].includes(state.job.status)) return;
    try { onJobUpdate(await API.job(id)); } catch { /* WS всё равно сообщит */ }
    setTimeout(tick, 1000);
  };
  setTimeout(tick, 1000);
}

function onJobUpdate(job) {
  if (!state.job || job.id !== state.job.id) return;
  state.job = job;
  const bar = $id('jobBar');
  const total = job.frames_total;
  bar.classList.toggle('indeterminate', job.status === 'running' && !total);
  bar.firstElementChild.style.width = `${Math.round((job.progress || 0) * 100)}%`;
  const parts = [job.message || job.status];
  if (total) parts.push(`${job.frames_done}/${total}`);
  if (job.speed_fps) parts.push(`${job.speed_fps} к/с`);
  if (job.eta_sec) parts.push(`осталось ${fmtEta(job.eta_sec)}`);
  $id('jobText').textContent = parts.join(' · ');
  if (!['done', 'error', 'cancelled'].includes(job.status)) return;

  $id('btnRun').disabled = false;
  $id('jobBox').hidden = true;
  const files = (job.result && job.result.files) || [];
  state.freshOutput = new Set(files.map(f => f.split(/[\\/]/).pop()));
  if (job.status === 'done' && job.result) {
    const r = job.result;
    const names = [...state.freshOutput];
    toast('Готово!', names.length > 1 ? `Файлов: ${names.length} · ${fmtBytes(r.size_bytes)} · ${r.elapsed_sec.toFixed(1)} с` : `${names[0]} · ${fmtBytes(r.size_bytes)} · ${r.elapsed_sec.toFixed(1)} с`, 'ok', 6000);
    if (r.warnings && r.warnings.length) toast('Замечания', r.warnings.join('\n'), 'warn', 7000);
    refreshOutputs();
  } else if (job.status === 'cancelled') {
    toast('Обработка отменена', files.length ? `Готовые файлы сохранены: ${files.length}` : '', 'warn', 3000);
    if (files.length) refreshOutputs();
  } else {
    showJobErrors(job.result ? job.result.errors : [job.message]);
    toast('Ошибка обработки', (job.result && job.result.errors[0]) || job.message, 'err', 7000);
    if (files.length) refreshOutputs();
  }
}

function showJobErrors(errors) {
  const host = $id('jobErrors'); clear(host);
  for (const er of errors || []) host.append(h('div.diag', {}, er));
}

// ------------------------------------------------------------------------------------- результаты ----
async function refreshOutputs() {
  let files = [];
  try { files = (await API.outputs()).files; } catch { return; }
  const host = $id('results'); clear(host);
  if (!files.length) { host.append(h('div.muted.small', {}, 'Пока ничего не сохранено.')); return; }
  const fresh = state.freshOutput instanceof Set ? state.freshOutput : new Set();
  for (const f of files.slice(0, Math.max(8, fresh.size + 4))) {
    const ext = f.name.split('.').pop().toLowerCase();
    const url = `/outputs/${encodeURIComponent(f.name)}`;
    const thumb = h('div.res-thumb');
    if (['png', 'jpg', 'jpeg', 'webp', 'gif', 'apng', 'bmp'].includes(ext)) thumb.append(h('img', { src: url, loading: 'lazy', alt: '' }));
    else if (['mp4', 'webm', 'mov', 'm4v'].includes(ext)) {
      const v = h('video', { src: `${url}#t=0.1`, muted: true, preload: 'metadata', playsInline: true });
      v.addEventListener('error', () => { v.remove(); thumb.textContent = ext.toUpperCase(); });
      thumb.append(v);
    } else thumb.textContent = ext.toUpperCase();
    const item = h('div.res-item', { class: fresh.has(f.name) ? 'fresh' : '' }, thumb,
      h('div', {}, h('div.res-name', {}, f.name), h('div.res-meta', {}, `${fmtBytes(f.size_bytes)} · ${new Date(f.modified * 1000).toLocaleTimeString()}`)),
      h('div.row', {},
        h('a.btn.xs.icon', { href: `/api/outputs/${encodeURIComponent(f.name)}/download`, title: 'Скачать', html: iconSvg('download', 14) }),
        h('a.btn.xs.icon', { href: url, target: '_blank', rel: 'noopener', title: 'Открыть', html: iconSvg('open', 14) }),
        h('button.btn.xs.danger.icon', { type: 'button', title: 'Удалить', html: iconSvg('close', 14), onclick: async () => { await API.deleteOutput(f.name); refreshOutputs(); } })));
    host.append(item);
  }
}

// -------------------------------------------------------------------------------------- пайплайны ----
async function refreshPresets() {
  try { state.presets = (await API.pipelines()).pipelines; } catch { return; }
  if (presetPicker) presetPicker.setPresets(state.presets);
}

async function loadPresetByName(name) {
  try {
    const spec = await API.pipeline(name);
    if (spec.clips && spec.clips.length && state.project.clips.length && !confirm(`Пайплайн «${name}» содержит таймлайн (клипов: ${spec.clips.length}) и заменит текущий проект. Продолжить?`)) return;
    await applySpec(spec, { target: 'chain' });
    state.activePreset = name;
    if (presetPicker) presetPicker.setValue(name);
    toast('Пайплайн загружен', name, 'ok', 1800);
  } catch (e) {
    toast('Не удалось загрузить', e.message, 'err');
  }
}

// ===================================================================== MCP-карточка и прочий интерфейс ====
async function loadMcp() {
  const body = $id('mcpBody');
  try {
    const info = await API.mcpInfo();
    clear(body);
    if (!info.enabled) { body.append(h('div.muted.small', {}, 'MCP-эндпоинт отключён в jclarity.toml ([mcp] enabled = false). Сервер stdio всё равно доступен командой ниже.')); }
    body.append(h('div.small', { style: { marginBottom: '8px' } }, 'MCP позволяет ИИ-агентам (Claude Desktop, Cursor, Cline, Claude Code…) самим писать шейдеры, раскладывать клипы по слоям, нарезать их, смотреть результат и экспортировать видео.'));
    const code = (label, text) => h('div', { style: { marginBottom: '10px' } }, h('div.small.muted', { style: { marginBottom: '3px' } }, label),
      h('div.copy-row', {}, h('pre.code-block', { style: { margin: 0, paddingRight: '60px' } }, text), h('button.btn.xs', { type: 'button', onclick: async () => { toast((await copyText(text)) ? 'Скопировано' : 'Не удалось скопировать', '', 'ok', 1200); } }, 'Копия')));
    if (info.http_url) body.append(code('Streamable HTTP (когда запущена эта программа)', JSON.stringify(info.http_config, null, 2)));
    body.append(code('stdio — для Claude Desktop / Cursor / Cline (клиент сам запускает сервер)', JSON.stringify(info.stdio_config, null, 2)));
    body.append(code('Claude Code (одна команда)', info.claude_code_command));
    if (!info.write_enabled) body.append(h('div.banner.warn', {}, 'Запись шейдеров и пайплайнов агентам запрещена ([mcp] allow_write = false).'));
    body.append(h('div.small.muted', {}, `Инструменты (${info.tools.length}):`));
    const list = h('div.tool-list');
    for (const t of info.tools) list.append(h('span.badge', { title: t.description }, t.name));
    body.append(list);
  } catch (e) { clear(body); body.append(h('div.muted.small', {}, `Не удалось получить сведения: ${e.message}`)); }
}

// ============================================================================ привязка интерфейса ====
const VIEW_ORDER = ['result', 'source', 'split', 'diff', 'alpha', 'uv'];

function bindStaticUi() {
  bindCards();
  bindLibrary();
  bindPipelineCard();
  bindViewControls();
  bindTransport();
  bindTimelineTools();
  bindExportCard();
  bindResizer();
  bindKeyboard();
  window.addEventListener('resize', debounce(applyTimelineHeight, 120));
  window.addEventListener('pagehide', () => saveSession.flush());      // не терять последнюю правку, если вкладку закрыли сразу
}

function bindCards() {
  $$('.card.collapsible > .card-h').forEach(hd => hd.addEventListener('click', () => {
    const card = hd.parentElement; card.classList.toggle('collapsed');
    if (card.id === 'cardMcp' && !card.classList.contains('collapsed') && !card.dataset.loaded) { card.dataset.loaded = '1'; loadMcp(); }
    if (card.id === 'cardJson') refreshSpecJson();
  }));
  $id('chipHot').addEventListener('click', async () => {
    try {
      const st = await fetch('/api/hot-reload/status').then(r => r.json());
      toast(`Hot Reload: ${st.enabled ? 'включён' : 'выключен'}`, `Перезагрузок с запуска: ${st.reload_count} · клиентов: ${st.clients}\nШейдеры и интерфейс обновляются на лету, код Python — перезапуском сервера.`, 'info', 6000);
    } catch (e) { toast('Нет связи с сервером', e.message, 'err'); }
  });
}

/** Медиатека: выбор файлов, перетаскивание и тест-карта. */
function bindLibrary() {
  const pick = $id('filePick');
  pick.setAttribute('accept', ACCEPT_ATTR);
  $id('btnPick').addEventListener('click', e => { e.stopPropagation(); pick.click(); });
  $id('dz').addEventListener('click', () => pick.click());
  $id('dz').addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick.click(); } });
  pick.addEventListener('change', () => { if (pick.files.length) handleFiles([...pick.files]); pick.value = ''; });
  $id('btnTestcard').addEventListener('click', async e => { e.stopPropagation(); await addTestcard(); applyDefaultFormat(); });
  $id('testVariant').addEventListener('change', e => { state.variant = e.target.value; saveSession(); });
}

/** Карточка «Конвейер шейдеров»: область (клип / общие), добавление шейдеров, пресеты. */
function bindPipelineCard() {
  addShaderPicker = createShaderPicker({
    input: $id('addShaderInput'),
    list: $id('addShaderHints'),
    emptyText: 'нет шейдеров — создайте в песочнице',
    clearOnSelect: true,
    onSelect: sh => addPassToChain(sh.name),
  });
  addShaderPicker.setShaders(state.shaders);
  $id('btnAddPass').addEventListener('click', () => {
    const res = addShaderPicker.resolve();
    if (res.shader) {
      addShaderPicker.setValue('');
      addShaderPicker.close();
      addPassToChain(res.shader.name);
    } else if (res.reason === 'empty') {
      $id('addShaderInput').focus();
    } else if (res.reason === 'ambiguous') {
      $id('addShaderInput').focus();
      addShaderPicker.open();
    } else {
      toast('Шейдер не найден', addShaderPicker.getValue().trim(), 'warn', 2200);
    }
  });
  $$('#scopeSeg button').forEach(b => b.addEventListener('click', () => {
    if (state.scope === b.dataset.scope) return;
    state.scope = b.dataset.scope;
    renderPasses();
    updateBanners();
    saveSession();
  }));
  $id('btnChainToAll').addEventListener('click', chainToAll);
  $id('btnCollapseAll').addEventListener('click', () => {
    const list = chain();
    if (!list || !list.length) return;
    const allCollapsed = list.every(p => p.collapsed);
    list.forEach(p => { p.collapsed = !allCollapsed; });
    renderPasses();
    saveSession();
  });

  presetPicker = createPresetPicker({
    input: $id('presetInput'),
    list: $id('presetHints'),
    onSelect: p => loadPresetByName(p.name),
  });
  presetPicker.setPresets(state.presets);
  $id('btnPresetLoad').addEventListener('click', async () => {
    const res = presetPicker.resolve();
    if (res.preset) await loadPresetByName(res.preset.name);
    else if (res.reason === 'empty' || res.reason === 'ambiguous') { $id('presetInput').focus(); presetPicker.open(); }
    else toast('Пресет не найден', presetPicker.getValue().trim(), 'warn', 2200);
  });
  $id('btnPresetSave').addEventListener('click', async () => {
    if (!chain()) { toast('Выберите клип', 'Сохраняется цепочка шейдеров выбранного клипа — щёлкните по клипу на таймлайне.', 'warn', 3500); return; }
    const defName = state.activePreset || presetPicker.getValue().trim() || 'my_pipeline';
    const name = prompt('Название пайплайна:', defName);
    if (!name) return;
    try {
      await API.savePipeline(name, presetSpec(name));
      state.activePreset = name;
      presetPicker.setValue(name);
      await refreshPresets();
      toast('Пайплайн сохранён', name, 'ok', 1800);
    } catch (e) { toast('Не удалось сохранить', e.message, 'err'); }
  });
  $id('btnPresetDelete').addEventListener('click', async () => {
    const res = presetPicker.resolve();
    const n = (res.preset && res.preset.name) || state.activePreset;
    if (!n) { $id('presetInput').focus(); presetPicker.open(); return; }
    if (!confirm(`Удалить пайплайн «${n}»?`)) return;
    try { await API.deletePipeline(n); } catch (e) { toast('Не удалось удалить', e.message, 'err'); return; }
    if (state.activePreset === n) state.activePreset = '';
    presetPicker.setValue('');
    refreshPresets();
  });
}

/** Пресет — это цепочка шейдеров, которую сейчас редактируют (клипа или общая), в классическом виде ``input + passes``:
 * так же устроены готовые пайплайны в pipelines/, и такой файл можно целиком отдать в REST/MCP. */
function presetSpec(name) {
  const x = exportBlock('all');
  delete x.frame_at_sec;
  delete x.timeline_mode;
  return {
    name,
    input: { kind: 'procedural', width: 1280, height: 720, fps: 30, duration_sec: 3, test_pattern: state.variant },
    passes: M.passesToSpec(chain() || []),
    export: x,
  };
}

/** Окно предпросмотра: режимы, масштаб, пиксель-инспектор, кадр в PNG, мышь для шейдеров. */
function bindViewControls() {
  $$('#viewSeg button').forEach(b => b.addEventListener('click', () => setView(b.dataset.mode)));
  $id('zoomSelect').addEventListener('change', e => { state.zoom = e.target.value; layoutCanvas(); saveSession(); });
  $id('btnInspect').addEventListener('click', () => {
    state.inspect = !state.inspect;
    $id('btnInspect').classList.toggle('primary', state.inspect);
    $id('inspector').hidden = !state.inspect;
    if (!state.inspect) previewer.inspect(null);
    $id('glCanvas').style.cursor = state.view === 'split' ? 'col-resize' : state.inspect ? 'crosshair' : 'default';
    updateClipTransformOverlay();
  });
  $id('btnSnap').addEventListener('click', async () => {
    const blob = await previewer.snapshot();
    if (blob) downloadBlob(blob, `${state.exp.name || 'frame'}_frame.png`);
  });
  const cv = $id('glCanvas');
  let dragging = false;
  cv.addEventListener('pointerdown', e => {
    const p = canvasPoint(e); previewer.setMouse(p.x, p.y, true, true);
    if (state.view === 'split') { dragging = true; cv.setPointerCapture(e.pointerId); previewer.setSplit(p.u); }
  });
  cv.addEventListener('pointermove', e => {
    const p = canvasPoint(e); previewer.setMouse(p.x, p.y, e.buttons === 1);
    if (dragging) previewer.setSplit(p.u);
    if (state.inspect) previewer.inspect(p.x, p.y);
  });
  cv.addEventListener('pointerup', () => { dragging = false; });

  // Масштабирование выбранного клипа прямо в canvas: колёсиком мыши или за угловые маркеры.
  let wheelUndoOpen = false, wheelTimer = null;
  const endWheelScale = () => {
    if (!wheelUndoOpen) return;
    wheelUndoOpen = false;
    $id('clipTransform').classList.remove('active');
    commit('Масштаб клипа');
  };
  cv.addEventListener('wheel', e => {
    const c = primaryClip();
    if (!c || !clipVisibleAtPlayhead(c) || state.view === 'split' || state.inspect) return;
    e.preventDefault();
    if (!wheelUndoOpen) { wheelUndoOpen = true; begin(); $id('clipTransform').classList.add('active'); }
    const factor = Math.exp(-e.deltaY * 0.0012);
    M.setClipScale(state.project, c.id, (c.scale ?? 1) * factor);
    player.tick(performance.now());
    syncClipCardValues(c);
    clearTimeout(wheelTimer);
    wheelTimer = setTimeout(endWheelScale, 350);
  }, { passive: false });

  const tr = $id('clipTransform');
  let tfDrag = null;
  tr.addEventListener('pointerdown', e => {
    const rotHdl = e.target.closest('.clip-handle.rot');
    const hdl = !rotHdl && e.target.closest('.clip-handle');
    const boxEl = e.target.closest('.clip-box');
    const c = primaryClip();
    if (!c || (!rotHdl && !hdl && !boxEl)) return;
    e.preventDefault(); e.stopPropagation();
    const r = cv.getBoundingClientRect();
    begin();
    if (rotHdl) {
      const cx = r.left + r.width * (0.5 + (c.x ?? 0)), cy = r.top + r.height * (0.5 + (c.y ?? 0));
      const a0 = Math.atan2(e.clientY - cy, e.clientX - cx);
      tfDrag = { mode: 'rotate', id: c.id, cx, cy, a0, r0: c.rotation ?? 0 };
      rotHdl.setPointerCapture(e.pointerId);
    } else if (hdl) {
      const cx = r.left + r.width * (0.5 + (c.x ?? 0)), cy = r.top + r.height * (0.5 + (c.y ?? 0));
      const d0 = Math.max(8, Math.hypot(e.clientX - cx, e.clientY - cy));
      tfDrag = { mode: 'scale', id: c.id, cx, cy, d0, s0: c.scale ?? 1 };
      hdl.setPointerCapture(e.pointerId);
    } else {
      tfDrag = { mode: 'move', id: c.id, startX: e.clientX, startY: e.clientY, x0: c.x ?? 0, y0: c.y ?? 0, w: Math.max(1, r.width), h: Math.max(1, r.height) };
      boxEl.setPointerCapture(e.pointerId);
    }
    tr.classList.add('active');
  });
  tr.addEventListener('pointermove', e => {
    if (!tfDrag) return;
    const c = M.clipById(state.project, tfDrag.id);
    if (!c) return;
    if (tfDrag.mode === 'rotate') {
      const a = Math.atan2(e.clientY - tfDrag.cy, e.clientX - tfDrag.cx);
      let delta = (a - tfDrag.a0) * 180 / Math.PI;
      while (delta > 180) delta -= 360;
      while (delta < -180) delta += 360;
      let deg = tfDrag.r0 + delta;
      if (e.shiftKey) deg = Math.round(deg / 15) * 15;
      while (deg > 180) deg -= 360;
      while (deg < -180) deg += 360;
      M.setClipRot(state.project, c.id, deg);
    } else if (tfDrag.mode === 'scale') {
      const d = Math.hypot(e.clientX - tfDrag.cx, e.clientY - tfDrag.cy);
      M.setClipScale(state.project, c.id, tfDrag.s0 * (d / tfDrag.d0));
    } else {
      M.setClipPos(state.project, c.id, {
        x: tfDrag.x0 + (e.clientX - tfDrag.startX) / tfDrag.w,
        y: tfDrag.y0 + (e.clientY - tfDrag.startY) / tfDrag.h,
      });
    }
    player.tick(performance.now());
    syncClipCardValues(c);
  });
  const finishTfDrag = () => {
    if (!tfDrag) return;
    const label = tfDrag.mode === 'rotate' ? 'Поворот клипа' : tfDrag.mode === 'scale' ? 'Масштаб клипа' : 'Позиция клипа';
    tfDrag = null;
    tr.classList.remove('active');
    commit(label);
  };
  tr.addEventListener('pointerup', finishTfDrag);
  tr.addEventListener('pointercancel', finishTfDrag);
  tr.addEventListener('dblclick', e => {
    const c = primaryClip();
    if (!c) return;
    if (e.target.closest('.clip-handle.rot')) {
      begin(); M.setClipRot(state.project, c.id, 0); commit('Сброс поворота');
    } else if (e.target.closest('.clip-handle')) {
      begin(); M.setClipScale(state.project, c.id, 1); commit('Сброс масштаба');
    } else if (e.target.closest('.clip-box')) {
      begin(); M.setClipPos(state.project, c.id, { x: 0, y: 0 }); commit('Сброс позиции');
    }
  });
}

/** Кнопки воспроизведения. */
function bindTransport() {
  $id('btnPlay').addEventListener('click', () => player.toggle());
  $id('btnToStart').addEventListener('click', () => player.seek(0));
  $id('btnToEnd').addEventListener('click', goToEnd);
  $id('btnStepBack').addEventListener('click', () => stepFrames(-1));
  $id('btnStepFwd').addEventListener('click', () => stepFrames(1));
  $id('btnMute').addEventListener('click', () => { player.setMuted(!player.muted); saveSession(); });
  $id('btnLoop').addEventListener('click', () => { player.setLoop(!player.loop); saveSession(); });
}

function stepFrames(n) { player.pause(); player.step(n); }
function stepSeconds(s) { player.pause(); player.seek(player.time + s); }
/** «В конец» — на последний кадр, а не за него: на самой границе под плейхедом уже нет ни одного клипа. */
function goToEnd() { player.pause(); player.seek(Math.max(0, player.duration - 1 / player.fps)); }

/** Инструменты правки таймлайна и масштаб. */
function bindTimelineTools() {
  $id('btnSplit').addEventListener('click', () => splitAtPlayhead());
  $id('btnDelete').addEventListener('click', () => deleteSelected());
  $id('btnRippleDelete').addEventListener('click', () => deleteSelected({ ripple: true }));
  $id('btnDuplicate').addEventListener('click', () => duplicateSelected());
  $id('btnUndo').addEventListener('click', undo);
  $id('btnRedo').addEventListener('click', redo);
  $id('btnAddLayer').addEventListener('click', addLayer);
  $id('btnSnapTl').addEventListener('click', () => {
    timeline.snap = !timeline.snap;
    state.tl.snap = timeline.snap;
    updateToolbarState();
    saveSession();
  });
  $id('btnZoomOut').addEventListener('click', () => timeline.zoomBy(1 / 1.4));
  $id('btnZoomIn').addEventListener('click', () => timeline.zoomBy(1.4));
  $id('btnFit').addEventListener('click', () => timeline.fit());
  $id('tlZoom').addEventListener('input', e => timeline.setZoom(ppsFromSlider(+e.target.value)));
}

/** Экспорт, результаты, JSON-спецификация. */
function bindExportCard() {
  $id('outName').addEventListener('input', e => { state.exp.name = e.target.value; state.nameTouched = true; refreshSpecJson(); saveSession(); });
  $id('optOverwrite').addEventListener('change', e => { state.exp.overwrite = e.target.checked; refreshSpecJson(); saveSession(); });
  $id('btnRun').addEventListener('click', runExport);
  $id('btnCancel').addEventListener('click', async () => {
    if (!state.job) return;
    try { await API.cancelJob(state.job.id); $id('jobText').textContent = 'Отмена…'; } catch (e) { toast('Не удалось отменить', e.message, 'err'); }
  });
  $id('btnRefreshOutputs').addEventListener('click', refreshOutputs);
  $id('btnSpecApply').addEventListener('click', async () => {
    try { await applySpec(JSON.parse($id('specJson').value)); toast('Спецификация применена', '', 'ok', 1500); } catch (e) { toast('Ошибка в JSON', e.message, 'err'); }
  });
  $id('btnSpecCopy').addEventListener('click', async () => toast((await copyText($id('specJson').value)) ? 'Скопировано' : 'Не удалось скопировать', '', 'ok', 1200));
}

/** Горячие клавиши. Привязаны к физическим клавишам (event.code), а не к символам: работают и в русской раскладке. */
function bindKeyboard() {
  window.addEventListener('keydown', e => {
    const t = e.target;
    const typing = !!t && (t.isContentEditable || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT'
      || (t.tagName === 'INPUT' && !['range', 'checkbox', 'radio', 'button'].includes(t.type)));
    const mod = e.ctrlKey || e.metaKey;
    if (mod && e.code === 'Enter') { e.preventDefault(); runExport(); return; }
    if (typing || !player || e.altKey) return;
    const c = e.code;

    if (mod) {
      if (e.repeat) return;
      if (c === 'KeyZ') { e.preventDefault(); if (e.shiftKey) redo(); else undo(); }
      else if (c === 'KeyY') { e.preventDefault(); redo(); }
      else if (c === 'KeyD') { e.preventDefault(); duplicateSelected(); }
      else if (c === 'KeyA') { e.preventDefault(); host.select(state.project.clips.map(x => x.id)); }
      return;
    }

    if (/^Digit[1-6]$/.test(c)) { setView(VIEW_ORDER[+c.slice(5) - 1]); return; }
    switch (c) {
      case 'Space': e.preventDefault(); if (!e.repeat) player.toggle(); break;
      case 'ArrowLeft': e.preventDefault(); if (e.shiftKey) stepSeconds(-1); else stepFrames(-1); break;
      case 'ArrowRight': e.preventDefault(); if (e.shiftKey) stepSeconds(1); else stepFrames(1); break;
      case 'Home': e.preventDefault(); player.seek(0); break;
      case 'End': e.preventDefault(); goToEnd(); break;
      case 'KeyS': if (!e.repeat) splitAtPlayhead(); break;
      case 'Delete': case 'Backspace': e.preventDefault(); if (!e.repeat) deleteSelected({ ripple: e.shiftKey }); break;
      case 'KeyM': if (!e.repeat) { player.setMuted(!player.muted); saveSession(); } break;
      case 'KeyL': if (!e.repeat) { player.setLoop(!player.loop); saveSession(); } break;
      case 'Equal': case 'NumpadAdd': timeline.zoomBy(1.25); break;
      case 'Minus': case 'NumpadSubtract': timeline.zoomBy(1 / 1.25); break;
      default: break;
    }
  });
}

// ================================================================================== сессия ===========
// В localStorage хранится проект целиком (слои, клипы, источники, шейдеры с параметрами) и настройки интерфейса,
// поэтому после перезагрузки страницы таймлайн возвращается таким, каким его оставили. Файлы проверяются на сервере.
const SESSION_VERSION = 2;
let savedSession = null;          // что лежало в localStorage в момент загрузки страницы

const saveSession = debounce(() => {
  if (!state.sessionReady) return;                     // пока сессия не прочитана, затирать её нельзя
  const p = state.project;
  storeSet('studio', {
    v: SESSION_VERSION,
    project: {
      media: p.media, layers: p.layers, seq: p.seq,
      clips: p.clips.map(c => ({ ...c, passes: c.passes.filter(x => !x.missing) })),
      masterPasses: p.masterPasses.filter(x => !x.missing),
    },
    exp: { ...state.exp }, view: state.view, zoom: state.zoom, variant: state.variant, scope: state.scope,
    activeLayer: state.activeLayer, selection: [...state.selection], placeholder: state.placeholderId || null,
    tl: { pps: state.tl.pps, snap: state.tl.snap, height: state.tl.height },
    muted: !!(player && player.muted), loop: !!(player && player.loop),
  });
}, 400);

/** Настройки интерфейса — до всего остального, чтобы элементы сразу показывали сохранённые значения. */
function restoreUiPrefs() {
  const s = savedSession = storage('studio', null);
  if (!s || typeof s !== 'object') return;
  if (s.exp) state.exp = { ...DEFAULT_EXPORT, ...s.exp };
  state.exp.userPickedFormat = !!(s.exp && s.exp.userPickedFormat);
  state.nameTouched = state.exp.name !== DEFAULT_EXPORT.name;
  if (s.zoom) { state.zoom = s.zoom; $id('zoomSelect').value = s.zoom; }
  if (s.variant) { state.variant = s.variant; $id('testVariant').value = s.variant; }
  if (s.scope === 'clip' || s.scope === 'master') state.scope = s.scope;
  if (s.tl && typeof s.tl === 'object') {
    if (Number.isFinite(s.tl.pps)) state.tl.pps = s.tl.pps;
    if (typeof s.tl.snap === 'boolean') state.tl.snap = s.tl.snap;
    if (Number.isFinite(s.tl.height)) state.tl.height = s.tl.height;
  }
  if (VIEW_ORDER.includes(s.view)) setView(s.view);
  $id('outName').value = state.exp.name; $id('optOverwrite').checked = !!state.exp.overwrite;
}

/** Проект из сессии: файлы проверяются на сервере, шейдеры подгружаются и компилируются. */
async function restoreProject(s) {
  const raw = M.normalizeProject(s.project);
  const lostMedia = [];
  await Promise.all(Object.keys(raw.media).map(async id => {
    const m = raw.media[id];
    if (m.kind === 'testcard') return;
    try { raw.media[id] = { ...mediaFromFile(await fileFromLibrary(m.path)), id, name: m.name }; }
    catch { lostMedia.push(m.name || m.path); delete raw.media[id]; }
  }));
  raw.clips = raw.clips.filter(c => raw.media[c.media]);
  if (lostMedia.length) toast('Файлы не найдены', `Клипы убраны из проекта: ${lostMedia.join(', ')}`, 'warn', 6000);
  if (!raw.clips.length) return false;

  const lostShaders = new Set();
  const names = new Set([...raw.masterPasses, ...raw.clips.flatMap(c => c.passes)].map(x => x.shader));
  await Promise.all([...names].map(async name => {
    if (!state.shaders.some(x => x.name === name)) { lostShaders.add(name); return; }
    try { await ensureShader(name); } catch { lostShaders.add(name); }
  }));
  const fix = list => (list || []).filter(x => !lostShaders.has(x.shader)).map(x => ({
    id: x.id, shader: x.shader, enabled: x.enabled !== false, collapsed: !!x.collapsed, missing: false,
    params: mergeParams(x.params || {}, state.shaderCache.get(x.shader).compile.uniforms),
  }));
  for (const c of raw.clips) c.passes = fix(c.passes);
  raw.masterPasses = fix(raw.masterPasses);
  if (lostShaders.size) toast('Шейдеры не найдены', `Убраны из проекта: ${[...lostShaders].join(', ')}`, 'warn', 6000);

  state.project = raw;
  syncPassCounter();
  const seen = new Set();
  for (const p of allPasses()) { if (!p.id || seen.has(p.id)) p.id = nextPassId(); seen.add(p.id); }

  const wanted = (s.selection || []).filter(id => M.clipById(raw, id));
  state.selection = new Set(!wanted.length && raw.clips.length === 1 ? [raw.clips[0].id] : wanted);
  state.activeLayer = M.layerById(raw, s.activeLayer) ? s.activeLayer : raw.layers[0].id;
  state.placeholderId = M.clipById(raw, s.placeholder) ? s.placeholder : null;
  return true;
}

async function restoreSession() {
  const s = savedSession;
  state.restored = false;
  try {
    if (s && s.v === SESSION_VERSION && s.project && Array.isArray(s.project.clips)) {
      state.restored = await restoreProject(s);
    } else if (s && Array.isArray(s.passes) && s.passes.length) {
      // сессия прежней версии студии (одна цепочка шейдеров на один источник) → цепочка клипа-тест-карты
      const clip = await addTestcard({ quiet: true });
      for (const p of s.passes) {
        if (!state.shaders.some(x => x.name === p.shader)) continue;
        const pass = await addPass(p.shader, p.params || {}, p.enabled !== false, { append: true, target: clip.passes });
        if (pass) pass.collapsed = !!p.collapsed;
      }
    }
  } catch (e) {
    console.error('Не удалось восстановить сессию', e);
    toast('Сессия не восстановлена', e.message, 'warn', 5000);
    state.project = M.createProject();
    state.selection = new Set();
    state.activeLayer = state.project.layers[0].id;
  }
  if (player && s) { player.setMuted(!!s.muted); player.setLoop(!!s.loop); }
  state.sessionReady = true;
}

init().catch(e => { console.error(e); toast('Ошибка запуска', e.message, 'err', 10000); });
