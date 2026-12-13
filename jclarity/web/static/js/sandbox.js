// JClarity — песочница шейдеров: редактор → компиляция через Slang → живой предпросмотр с режимами отладки.

import { $, $$, h, clear, debounce, fmtTime, copyText, downloadBlob, toast, setChip, storage, storeSet } from './lib/dom.js';
import { API } from './lib/api.js';
import { EventsClient, hotSwapCss } from './lib/events.js';
import { GLPreview } from './lib/gl.js';
import { CodeEditor } from './lib/editor.js';
import { installDropZone, classifyFile, KIND_LABEL } from './lib/source.js';
import { renderParams, defaultsOf } from './lib/params.js';
import { setIcon, iconSvg } from './lib/icons.js';
import { uploadMedia, loadSource } from './lib/media.js';
import { createShaderPicker } from './lib/shader_picker.js';

const $id = id => document.getElementById(id);
const TEST_SOURCES = [['colorbars', 'Тест-карта: цветные полосы'], ['gradient', 'Тест-карта: градиент UV'], ['checker', 'Тест-карта: шахматка'], ['alpha', 'Тест-карта: прозрачность']];

const state = {
  shaders: [], templates: [],
  openedName: null, dirty: false, language: 'slang',
  compile: null, seq: 0, glError: null, hadGood: false, lastUniforms: [],
  params: {}, source: { mode: 'testcard', variant: 'colorbars', file: null },
  tab: 'diag', log: [], inspect: false, view: 'result', diskChanged: null,
};
let previewer = null, editor = null, events = null, shaderPicker = null;

const languageFromName = name => (/\.(glsl|frag|fs)$/i.test(name) ? 'glsl' : 'slang');
const extFor = lang => (lang === 'glsl' ? '.glsl' : '.slang');

function log(msg, kind = 'info') {
  state.log.unshift({ t: new Date(), msg, kind });
  state.log.length = Math.min(state.log.length, 200);
  if (state.tab === 'log') renderConsole();
}

// ====================================================================================== запуск ======
async function init() {
  if (!GLPreview.supported()) {
    $id('viewport').append(h('div.banner.err', { style: { margin: '20px' } }, 'WebGL2 недоступен в этом браузере. Включите аппаратное ускорение или обновите браузер.'));
    return;
  }
  previewer = new GLPreview($id('glCanvas'), {
    onStats: s => { $id('fpsLabel').textContent = `${s.fps} к/с · ${s.w}×${s.h}`; },
    onInspect: onInspect,
    onError: (k, e) => setBanner('media', 'err', `Ошибка кадра (${k}): ${e.message}`),
  });
  window.__jc = { state, previewer, get editor() { return editor; }, compileNow: () => compileNow() };

  editor = new CodeEditor($id('editorHost'), {
    onChange: () => { setDirty(true); if ($id('autoCompile').checked) debouncedCompile(); },
    onSave: saveShader,
    onCompile: () => compileNow(),
  });

  mountIcons();
  bindUi();
  initSplitters();
  installDropZone({ overlay: $id('dropOverlay'), onFiles: handleFiles });

  events = new EventsClient({ onStatus: onEventsStatus });
  events.on('shader_updated', onShaderUpdated);
  events.on('shader_removed', onShaderRemoved);
  events.on('library_updated', () => { log('Изменилась общая библиотека — перекомпиляция'); compileNow(); });
  events.on('css_updated', m => hotSwapCss(m.file));
  events.on('ui_updated', () => setTimeout(() => location.reload(), 120));
  events.connect();

  previewer.start();
  renderSourceSelect();
  await Promise.all([loadShaderList(), loadTemplates()]);
  await openInitialDocument();
  await setPreviewSource(state.source);
  new ResizeObserver(layoutCanvas).observe($id('viewport'));
  layoutCanvas();
  setInterval(updateTransport, 120);
  window.addEventListener('beforeunload', e => { if (state.dirty) { e.preventDefault(); e.returnValue = ''; } });
}

function mountIcons() {
  setIcon($id('btnPlay'), 'pause');
  setIcon($id('btnReset'), 'restart');
  setIcon($id('btnInspect'), 'inspect', 'Пиксель');
  setIcon($id('btnSnap'), 'camera', 'Кадр');
  const di = document.querySelector('.drop-icon'); if (di) di.innerHTML = iconSvg('upload', 54);
}

function onEventsStatus(status, msg) {
  const chip = $id('chipHot');
  if (status === 'connected') setChip(chip, msg.hot_reload ? 'ok' : 'warn', msg.hot_reload ? 'Hot Reload: ВКЛ' : 'Hot Reload: выкл');
  else if (status === 'reconnecting') setChip(chip, 'warn', 'Сервер перезапускается…');
  else if (status === 'reloading') setChip(chip, 'ok', 'Обновление страницы…');
  else setChip(chip, 'err', 'Нет связи');
}

// ================================================================================== документы =======
async function loadShaderList() {
  try { state.shaders = (await API.shaders()).shaders; } catch (e) { toast('Нет списка шейдеров', e.message, 'err'); return; }
  if (shaderPicker) {
    shaderPicker.setShaders(state.shaders);
    if (document.activeElement !== $id('shaderInput')) shaderPicker.setValue(state.openedName || '');
  }
}

async function loadTemplates() {
  try { state.templates = (await API.templates()).templates; } catch { state.templates = []; }
  const menu = $id('newMenu'); clear(menu);
  for (const t of state.templates) {
    const b = h('button', { type: 'button' }, t.label, h('small', {}, t.language === 'glsl' ? '.glsl' : '.slang'));
    b.addEventListener('click', () => { menu.hidden = true; newFromTemplate(t); });
    menu.append(b);
  }
}

const confirmDiscard = () => !state.dirty || confirm('Есть несохранённые изменения. Отбросить их?');

function setDirty(d) {
  state.dirty = d;
  $id('fileName').classList.toggle('dirty', d);
  document.title = `${d ? '● ' : ''}${$id('fileName').value} — JClarity Песочница`;
}

function setLanguage(lang, { rename = true } = {}) {
  state.language = lang;
  $$('#langSeg button').forEach(b => b.classList.toggle('on', b.dataset.lang === lang));
  if (rename) {
    const input = $id('fileName');
    input.value = input.value.replace(/\.[^./\\]+$/, '') + extFor(lang);
  }
}

function uniqueName(base, lang) {
  const ext = extFor(lang);
  let n = 1, name = `${base}${ext}`;
  while (state.shaders.some(s => s.name === name)) name = `${base}_${++n}${ext}`;
  return name;
}

async function newFromTemplate(t) {
  if (!confirmDiscard()) return;
  state.openedName = null;
  state.params = {};
  editor.value = t.source;
  $id('fileName').value = uniqueName('untitled', t.language);
  setLanguage(t.language, { rename: false });
  setDirty(true);
  history.replaceState(null, '', '/sandbox?new=1');
  $id('btnToStudio').href = '/';
  await loadShaderList();
  await compileNow();
  editor.focus();
}

async function openShader(name, { force = false } = {}) {
  if (!force && !confirmDiscard()) { if (shaderPicker) shaderPicker.setValue(state.openedName || ''); return; }
  let data;
  try { data = await API.shader(name); } catch (e) { toast('Не удалось открыть шейдер', e.message, 'err'); return; }
  state.openedName = data.name;
  state.params = {};
  editor.value = data.source;
  $id('fileName').value = data.name;
  setLanguage(data.language, { rename: false });
  setDirty(false);
  state.diskChanged = null; setBanner('disk', 'info', null);
  history.replaceState(null, '', `/sandbox?shader=${encodeURIComponent(data.name)}`);
  $id('btnToStudio').href = `/?add=${encodeURIComponent(data.name)}`;
  storeSet('sandbox.last', data.name);
  await loadShaderList();
  applyCompileResult(data.compile_result);
  log(`Открыт ${data.name}`);
}

async function openInitialDocument() {
  const q = new URLSearchParams(location.search);
  const want = q.get('shader') || (q.get('new') ? null : storage('sandbox.last', null));
  if (want && state.shaders.some(s => s.name === want)) return openShader(want, { force: true });
  if (q.get('shader')) toast('Шейдер не найден', q.get('shader'), 'warn');
  const tpl = state.templates.find(t => t.id === 'slang') || state.templates[0];
  if (tpl) { state.openedName = null; editor.value = tpl.source; $id('fileName').value = uniqueName('untitled', tpl.language); setLanguage(tpl.language, { rename: false }); setDirty(!!q.get('new')); }
  await compileNow();
}

async function saveShader() {
  let name = $id('fileName').value.trim().replace(/[\\/]+/g, '_');
  if (!name) { toast('Укажите имя файла', '', 'warn'); return; }
  if (!/\.[A-Za-z]+$/.test(name)) name += extFor(state.language);
  if (!/\.(slang|glsl)$/i.test(name)) { toast('Недопустимое расширение', 'Используйте .slang или .glsl', 'warn'); return; }
  if (name !== state.openedName && state.shaders.some(s => s.name === name) && !confirm(`Файл «${name}» уже существует. Перезаписать?`)) return;
  try {
    const res = await API.saveShader(name, editor.value, languageFromName(name));
    state.openedName = res.name;
    $id('fileName').value = res.name;
    setLanguage(languageFromName(res.name), { rename: false });
    setDirty(false);
    state.diskChanged = null; setBanner('disk', 'info', null);
    history.replaceState(null, '', `/sandbox?shader=${encodeURIComponent(res.name)}`);
    $id('btnToStudio').href = `/?add=${encodeURIComponent(res.name)}`;
    storeSet('sandbox.last', res.name);
    await loadShaderList();
    applyCompileResult(res.compile_result);
    toast(res.created ? 'Шейдер создан' : 'Сохранено', res.name, 'ok', 1800);
    log(`Сохранено ${res.name}`);
  } catch (e) { toast('Не удалось сохранить', e.message, 'err'); }
}

async function deleteShader() {
  if (!state.openedName) { toast('Файл ещё не сохранён', 'Удалять нечего.', 'info'); return; }
  if (!confirm(`Удалить файл «${state.openedName}» с диска? Это действие необратимо.`)) return;
  try { await API.deleteShader(state.openedName); toast('Удалено', state.openedName, 'ok', 1800); } catch (e) { toast('Не удалось удалить', e.message, 'err'); return; }
  state.openedName = null; setDirty(false);
  await loadShaderList();
  const tpl = state.templates.find(t => t.id === 'slang') || state.templates[0];
  if (tpl) newFromTemplate(tpl);
}

// ===================================================================================== компиляция ====
const debouncedCompile = debounce(() => compileNow(), 450);

async function compileNow() {
  debouncedCompile.cancel();
  const seq = ++state.seq;
  setChip($id('chipCompile'), 'warn', 'Компиляция…');
  let cr;
  try { cr = await API.compile(editor.value, state.language); }
  catch (e) { setChip($id('chipCompile'), 'err', 'Нет связи с сервером'); setBanner('compile', 'err', e.message); return; }
  if (seq !== state.seq) return;       // пока ждали, текст изменился — результат устарел
  applyCompileResult(cr);
}

function mergeParams(old, uniforms) {
  const out = defaultsOf(uniforms);
  for (const u of uniforms) if (u.name in old && typeof old[u.name] === typeof out[u.name] && Array.isArray(old[u.name]) === Array.isArray(out[u.name])) out[u.name] = old[u.name];
  return out;
}

function applyCompileResult(cr) {
  state.compile = cr;
  editor.setDiagnostics(cr.diagnostics);
  const r = previewer.setShader('sandbox', cr);
  state.glError = r.ok ? null : (cr.success ? r.error : null);
  if (r.ok) state.hadGood = true;
  if (cr.success) {
    state.lastUniforms = cr.uniforms.filter(u => u.declared !== false);
    state.params = mergeParams(state.params, state.lastUniforms);
    renderParamsPanel();
  }
  previewer.setPasses([{ id: 'sandbox', key: 'sandbox', enabled: true, params: state.params }]);

  const errs = cr.diagnostics.filter(d => d.severity === 'error').length;
  const warns = cr.diagnostics.filter(d => d.severity === 'warning').length;
  const chip = $id('chipCompile');
  if (cr.success && r.ok) setChip(chip, warns ? 'warn' : 'ok', `✓ ${cr.compile_time_ms.toFixed(0)} мс${cr.cache_hit ? ' · кэш' : ''}${warns ? ` · предупреждений: ${warns}` : ''} · ${cr.slangc_version}`);
  else setChip(chip, 'err', errs ? `Ошибок: ${errs}` : 'Ошибка WebGL2');
  const cnt = $id('cntErr'); cnt.hidden = !(errs || state.glError); cnt.textContent = errs + (state.glError ? state.glError.errors.length : 0);
  updateBanners();
  renderConsole();
  log(cr.success ? `Скомпилировано за ${cr.compile_time_ms.toFixed(0)} мс` : `Ошибок компиляции: ${errs}`, cr.success ? 'ok' : 'err');
}

function renderParamsPanel() {
  renderParams($id('paramsBody'), state.lastUniforms, state.params, () => previewer.markDirty());
}

// ========================================================================== баннеры и консоль =======
const banners = new Map();
function setBanner(key, kind, text, action) {
  if (!text) banners.delete(key); else banners.set(key, { kind, text, action });
  const host = $id('banners'); clear(host);
  for (const [, b] of banners) {
    const el = h(`div.banner.${b.kind}`, {}, b.text);
    if (b.action) { const a = h('a', {}, b.action.label); a.addEventListener('click', b.action.fn); el.append(' ', a); }
    host.append(el);
  }
}

function updateBanners() {
  const cr = state.compile;
  if (cr && !cr.success) {
    const first = cr.diagnostics.find(d => d.severity === 'error');
    setBanner('compile', 'err', `Ошибка компиляции${first && first.line ? ` (строка ${first.line})` : ''}: ${first ? (first.full_message || first.message) : 'см. консоль'}. ${state.hadGood ? 'Показана последняя рабочая версия.' : 'Показан оригинал — шейдер ещё не компилировался успешно.'}`,
      first && first.line ? { label: 'Перейти →', fn: () => editor.goto(first.line, first.column) } : null);
  } else if (state.glError) {
    const e = state.glError.errors[0];
    setBanner('compile', 'err', `WebGL2 не принял шейдер (${state.glError.stage}): ${e ? e.message : state.glError.log}. Подробности — во вкладке «Диагностика».`);
  } else setBanner('compile', 'ok', null);
}

function setTab(tab) {
  state.tab = tab;
  $$('#consoleTabs button').forEach(b => b.classList.toggle('on', b.dataset.tab === tab));
  renderConsole();
}

function codeView(text, badLines = new Set()) {
  const box = h('div.src-view');
  text.split('\n').forEach((line, i) => box.append(h('div', {}, h('span.ln', {}, String(i + 1)), badLines.has(i + 1) ? h('span.bad', {}, line || ' ') : line)));
  return box;
}

function renderConsole() {
  const body = $id('consoleBody'); clear(body);
  const cr = state.compile;
  if (state.tab === 'log') {
    if (!state.log.length) body.append(h('div.muted', {}, 'Журнал пуст.'));
    for (const e of state.log) body.append(h('div.small', {}, h('span.muted.mono', {}, e.t.toLocaleTimeString() + '  '), e.msg));
    return;
  }
  if (!cr) { body.append(h('div.muted', {}, 'Ещё не компилировалось.')); return; }

  if (state.tab === 'diag') {
    if (cr.success && !state.glError) body.append(h('div.ok-line', {}, `✓ Компиляция успешна — ${cr.compile_time_ms.toFixed(0)} мс${cr.cache_hit ? ' (из кэша)' : ''} · точка входа «${cr.entry_point}» · ${cr.mode === 'slang' ? 'Slang' : cr.mode === 'shadertoy' ? 'Shadertoy → Slang' : cr.mode === 'glsl-legacy' ? 'GLSL (устаревший синтаксис обновлён)' : 'GLSL через Slang'}`));
    for (const n of cr.notes || []) body.append(h('div.small.muted', { style: { padding: '2px 6px' } }, 'ℹ ' + n));
    const mkRow = d => {
      const row = h(`div.diag-row.${d.severity}`, { title: 'Перейти к строке' },
        h('span.sev', {}, d.severity === 'error' ? '●' : d.severity === 'warning' ? '▲' : '•'),
        h('span.loc', {}, d.line ? `${d.line}:${d.column || 1}` : '—'),
        h('div', {}, d.message, d.code ? h('code', {}, d.code) : null, d.detail ? h('div.detail', {}, d.detail) : null));
      if (d.line) row.addEventListener('click', () => editor.goto(d.line, d.column || 1));
      return row;
    };
    for (const d of cr.diagnostics) body.append(mkRow(d));
    if (state.glError) {
      body.append(h('div.group-h', {}, `WebGL2 · ${state.glError.stage} (номера строк — во вкладке «GLSL (WebGL2)»)`));
      for (const e of state.glError.errors) body.append(h('div.diag-row.err', {}, h('span.sev', {}, '●'), h('span.loc', {}, e.line ? `GLSL:${e.line}` : '—'), h('div', {}, e.message)));
    }
    if (!cr.diagnostics.length && !state.glError && !cr.success) body.append(h('div.muted', {}, 'Нет сообщений.'));
  } else if (state.tab === 'glsl') {
    if (!cr.webgl2_source) { body.append(h('div.muted', {}, 'Итоговый GLSL появится после успешной компиляции Slang.')); return; }
    const bad = new Set((state.glError ? state.glError.errors : []).map(e => e.line).filter(Boolean));
    body.append(h('div.row', { style: { marginBottom: '6px' } }, h('span.small.muted.grow', {}, 'Именно этот код исполняется в вашем браузере (WebGL2). Серверный рендер использует тот же код с заголовком GLSL 3.30.'),
      h('button.btn.xs', { type: 'button', onclick: async () => toast((await copyText(cr.webgl2_source)) ? 'Скопировано' : 'Не удалось', '', 'ok', 1200) }, 'Копировать')));
    body.append(codeView(cr.webgl2_source, bad));
  } else if (state.tab === 'raw') {
    body.append(h('div.small.muted', { style: { marginBottom: '6px' } }, 'Сырой вывод slangc (Vulkan-диалект GLSL) до адаптации под WebGL2/OpenGL 3.30.'));
    body.append(codeView(cr.raw_glsl || '(пусто)'));
  } else if (state.tab === 'uniforms') {
    if (!cr.gl_uniforms.length) { body.append(h('div.muted', {}, 'Нет данных.')); return; }
    const BUILTIN = new Set(['u_time', 'u_frame', 'u_resolution', 'u_mouse', 'u_input_tex', 'u_source_tex']);
    const ui = new Set(cr.uniforms.map(u => u.name));
    const t = h('table.uni', {}, h('tr', {}, h('th', {}, 'Имя'), h('th', {}, 'Тип GLSL'), h('th', {}, 'Роль')));
    for (const u of cr.gl_uniforms) t.append(h('tr', {}, h('td', {}, u.name), h('td', {}, u.gl_type + (u.array_size ? `[${u.array_size}]` : '')),
      h('td', {}, BUILTIN.has(u.name) ? h('span.badge.accent', {}, 'задаёт JClarity') : u.is_sampler ? h('span.badge', {}, 'сэмплер') : ui.has(u.name) ? h('span.badge.ok', {}, 'параметр в UI') : h('span.badge', {}, 'не отображается'))));
    body.append(t);
  } else if (state.tab === 'refl') {
    body.append(h('pre.code-block', { style: { maxHeight: 'none' } }, cr.reflection ? JSON.stringify(cr.reflection, null, 2) : 'Рефлексия недоступна.'));
  }
}

// ======================================================================================= предпросмотр ===
function renderSourceSelect(extra = null) {
  const sel = $id('sourceSelect'); clear(sel);
  const g1 = h('optgroup', { label: 'Встроенные' });
  for (const [v, t] of TEST_SOURCES) g1.append(h('option', { value: `tc:${v}` }, t));
  sel.append(g1);
  const g2 = h('optgroup', { label: 'Ваш материал' });
  g2.append(h('option', { value: 'file' }, 'Выбрать файл…'));
  if (extra) g2.append(h('option', { value: 'cur' }, `${KIND_LABEL[extra.kind]}: ${extra.name}`));
  sel.append(g2);
  const src = state.source;
  sel.value = src.mode === 'file' && extra ? 'cur' : `tc:${src.variant}`;
}

async function setPreviewSource(src) {
  state.source = src;
  try {
    const video = await loadSource(previewer, src, { onStatus: st => st === 'proxy' && setBanner('media', 'info', 'Готовлю облегчённую копию для предпросмотра…') });
    bindVideo(video);
    setBanner('media', 'info', src.file && src.file.proxied ? 'Предпросмотр показывает облегчённую копию (оригинал в браузере не воспроизводится).' : null);
  } catch (e) {
    setBanner('media', 'err', `Не удалось открыть файл: ${e.message}`);
    state.source = { mode: 'testcard', variant: 'colorbars', file: null };
  }
  renderSourceSelect(state.source.mode === 'file' ? state.source.file : null);
  layoutCanvas();
}

let _vid = null, _vh = [];
function bindVideo(v) {
  if (_vid) for (const [ev, fn] of _vh) _vid.removeEventListener(ev, fn);
  _vid = v; _vh = [];
  if (!v) return;
  const on = (ev, fn) => { v.addEventListener(ev, fn); _vh.push([ev, fn]); };
  on('seeked', () => previewer.invalidateSource());
  on('play', updateTransport); on('pause', updateTransport);
}

async function handleFiles(files) {
  for (const f of files) {
    const kind = classifyFile(f);
    if (kind === 'shader') {
      if (!confirmDiscard()) continue;
      const text = await f.text();
      state.openedName = null; state.params = {};
      editor.value = text;
      $id('fileName').value = f.name;
      setLanguage(languageFromName(f.name), { rename: false });
      setDirty(true);
      history.replaceState(null, '', '/sandbox?new=1');
      $id('btnToStudio').href = '/';
      loadShaderList();
      await compileNow();
      toast('Шейдер открыт в редакторе', `${f.name} — нажмите «Сохранить», чтобы положить его в shaders/`, 'ok', 4000);
      return;
    }
    if (kind === 'pipeline') { toast('Это пайплайн', 'Откройте его в «Студии» — перетащите файл туда.', 'info'); continue; }
    try {
      const fileDesc = await uploadMedia(f, { onStatus: st => st === 'proxy' && setBanner('media', 'info', 'Готовлю облегчённую копию для предпросмотра…') });
      await setPreviewSource({ mode: 'file', variant: state.source.variant, file: fileDesc });
      toast(`${KIND_LABEL[fileDesc.kind]} загружено`, `${fileDesc.name} · ${fileDesc.info.width}×${fileDesc.info.height}`, 'ok', 2200);
    } catch (e) { toast('Не удалось загрузить файл', e.message, 'err', 5000); }
    return;
  }
}

function layoutCanvas() {
  if (!previewer) return;
  const vp = $id('viewport'), cv = $id('glCanvas');
  const { w, h: hh } = previewer.size;
  const scale = Math.max(0.02, Math.min((vp.clientWidth - 20) / w, (vp.clientHeight - 20) / hh, 8));
  cv.style.width = `${Math.round(w * scale)}px`;
  cv.style.height = `${Math.round(hh * scale)}px`;
}

function updateTransport() {
  if (!previewer || !previewer.source) return;
  setIcon($id('btnPlay'), previewer.playing ? 'pause' : 'play');
  const t = previewer.time;
  $id('timeLabel').textContent = previewer.isVideo ? `${fmtTime(t)} / ${fmtTime(previewer.source.el.duration || 0)}` : `t = ${t.toFixed(2)} с`;
}

function onInspect(v) {
  const box = $id('inspector'); const [r, g, b, a] = v.rgba;
  clear(box);
  box.append(h('div', {}, h('span.sw', { style: { background: `rgba(${r},${g},${b},${a / 255})` } }), `x=${v.x}  y=${v.y}`),
    h('div', {}, `uv = ${v.uv[0].toFixed(4)}, ${v.uv[1].toFixed(4)}`), h('div', {}, `RGBA = ${r}, ${g}, ${b}, ${a}`),
    h('div', {}, `float = ${(r / 255).toFixed(3)}, ${(g / 255).toFixed(3)}, ${(b / 255).toFixed(3)}`));
}

// ===================================================================================== hot reload ======
function onShaderUpdated(msg) {
  loadShaderList();
  if (msg.shader_name !== state.openedName) return;
  if (msg.source === editor.value) {          // это наше же сохранение (или совпадающий текст)
    if (msg.origin !== 'ui') { applyCompileResult(msg.compile_result); }
    return;
  }
  log(`Файл ${msg.shader_name} изменён извне (${msg.origin})`, 'warn');
  if (!state.dirty) {
    editor.value = msg.source;
    applyCompileResult(msg.compile_result);
    toast('Файл обновлён извне', `${msg.shader_name} — перезагружен из shaders/`, 'info', 3000);
  } else {
    state.diskChanged = msg;
    setBanner('disk', 'warn', `Файл «${msg.shader_name}» изменён на диске (${msg.origin}), а у вас есть несохранённые правки.`, {
      label: 'Загрузить версию с диска', fn: () => { editor.value = msg.source; setDirty(false); applyCompileResult(msg.compile_result); setBanner('disk', 'warn', null); },
    });
  }
}

function onShaderRemoved(msg) {
  if (msg.shader_name === state.openedName) {
    state.openedName = null; setDirty(true);
    loadShaderList();
    toast('Файл удалён с диска', `${msg.shader_name} — текст остался в редакторе, его можно сохранить заново.`, 'warn', 5000);
  } else loadShaderList();
}

// ======================================================================================== интерфейс =====
function bindUi() {
  shaderPicker = createShaderPicker({
    input: $id('shaderInput'),
    list: $id('shaderHints'),
    emptyText: 'Нет сохранённых шейдеров',
    clearOnSelect: false,
    onSelect: sh => { if (sh.name !== state.openedName || state.dirty) openShader(sh.name); },
  });
  $id('btnNew').addEventListener('click', e => { e.stopPropagation(); $id('newMenu').hidden = !$id('newMenu').hidden; });
  document.addEventListener('click', () => { $id('newMenu').hidden = true; });
  $id('btnSave').addEventListener('click', saveShader);
  $id('btnDelete').addEventListener('click', deleteShader);
  $id('btnCompile').addEventListener('click', () => compileNow());
  $id('autoCompile').checked = storage('sandbox.auto', true);
  $id('autoCompile').addEventListener('change', e => storeSet('sandbox.auto', e.target.checked));
  $id('fileName').addEventListener('input', e => {
    const lang = languageFromName(e.target.value);
    if (lang !== state.language) { setLanguage(lang, { rename: false }); if ($id('autoCompile').checked) debouncedCompile(); }
    setDirty(true);
  });
  $$('#langSeg button').forEach(b => b.addEventListener('click', () => {
    if (b.dataset.lang === state.language) return;
    setLanguage(b.dataset.lang); setDirty(true); compileNow();
  }));
  $$('#consoleTabs button').forEach(b => b.addEventListener('click', () => setTab(b.dataset.tab)));

  // предпросмотр
  $id('btnPlay').addEventListener('click', () => { previewer.toggle(); updateTransport(); });
  $id('btnReset').addEventListener('click', () => { previewer.seek(0); updateTransport(); });
  $id('viewSelect').addEventListener('change', e => { state.view = e.target.value; previewer.setViewMode(state.view); $id('glCanvas').style.cursor = state.view === 'split' ? 'col-resize' : state.inspect ? 'crosshair' : 'default'; });
  $id('qualitySelect').addEventListener('change', e => { previewer.setMaxDim(parseInt(e.target.value, 10)); layoutCanvas(); });
  $id('sourceSelect').addEventListener('change', async e => {
    const v = e.target.value;
    if (v === 'file') { $id('filePick').click(); renderSourceSelect(state.source.mode === 'file' ? state.source.file : null); }
    else if (v.startsWith('tc:')) await setPreviewSource({ mode: 'testcard', variant: v.slice(3), file: null });
  });
  const pick = $id('filePick');
  pick.setAttribute('accept', 'image/*,video/*,.mov,.mkv,.tif,.tiff,.avi');
  pick.addEventListener('change', () => { if (pick.files.length) handleFiles([...pick.files]); pick.value = ''; });
  $id('btnInspect').addEventListener('click', () => {
    state.inspect = !state.inspect;
    $id('btnInspect').classList.toggle('primary', state.inspect);
    $id('inspector').hidden = !state.inspect;
    if (!state.inspect) previewer.inspect(null);
    $id('glCanvas').style.cursor = state.inspect ? 'crosshair' : 'default';
  });
  $id('btnSnap').addEventListener('click', async () => { const blob = await previewer.snapshot(); if (blob) downloadBlob(blob, `${($id('fileName').value || 'shader').replace(/\.[^.]+$/, '')}_frame.png`); });
  $id('btnResetParams').addEventListener('click', () => { state.params = defaultsOf(state.lastUniforms); renderParamsPanel(); previewer.setPasses([{ id: 'sandbox', key: 'sandbox', enabled: true, params: state.params }]); });

  const cv = $id('glCanvas');
  const pt = e => { const r = cv.getBoundingClientRect(); return { x: ((e.clientX - r.left) / r.width) * cv.width, y: (1 - (e.clientY - r.top) / r.height) * cv.height, u: (e.clientX - r.left) / r.width }; };
  let drag = false;
  cv.addEventListener('pointerdown', e => { const p = pt(e); previewer.setMouse(p.x, p.y, true, true); if (state.view === 'split') { drag = true; cv.setPointerCapture(e.pointerId); previewer.setSplit(p.u); } });
  cv.addEventListener('pointermove', e => { const p = pt(e); previewer.setMouse(p.x, p.y, e.buttons === 1); if (drag) previewer.setSplit(p.u); if (state.inspect) previewer.inspect(p.x, p.y); });
  cv.addEventListener('pointerup', () => { drag = false; });

  $id('chipHot').addEventListener('click', async () => {
    const st = await fetch('/api/hot-reload/status').then(r => r.json());
    toast(`Hot Reload: ${st.enabled ? 'включён' : 'выключен'}`, `Перезагрузок: ${st.reload_count} · клиентов: ${st.clients}`, 'info', 4000);
  });
  window.addEventListener('keydown', e => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') { e.preventDefault(); saveShader(); return; }
    const t = e.target;
    if (t && (t.tagName === 'TEXTAREA' || t.tagName === 'INPUT' || t.tagName === 'SELECT')) return;
    if (e.code === 'Space') { e.preventDefault(); previewer.toggle(); updateTransport(); }
  });
}

function initSplitters() {
  const root = $id('sandbox');
  const saved = storage('sandbox.layout', {});
  if (saved.left) root.style.setProperty('--left', `${saved.left}px`);
  if (saved.console) $id('console').style.setProperty('--console-h', `${saved.console}px`);
  const drag = (el, onMove, onEnd) => {
    el.addEventListener('pointerdown', e => {
      el.setPointerCapture(e.pointerId); el.classList.add('drag');
      const move = ev => onMove(ev);
      const up = () => { el.classList.remove('drag'); el.removeEventListener('pointermove', move); el.removeEventListener('pointerup', up); onEnd && onEnd(); layoutCanvas(); };
      el.addEventListener('pointermove', move); el.addEventListener('pointerup', up);
    });
  };
  drag($id('vsplit'), e => {
    const w = Math.min(Math.max(320, e.clientX), window.innerWidth - 400);
    root.style.setProperty('--left', `${w}px`); saved.left = w; layoutCanvas();
  }, () => storeSet('sandbox.layout', saved));
  drag($id('hsplit'), e => {
    const pane = $id('editorHost').parentElement.getBoundingClientRect();
    const hh = Math.min(Math.max(60, pane.bottom - e.clientY), pane.height * 0.75);
    $id('console').style.setProperty('--console-h', `${hh}px`); saved.console = hh;
  }, () => storeSet('sandbox.layout', saved));
}

init().catch(e => { console.error(e); toast('Ошибка запуска песочницы', e.message, 'err', 10000); });
