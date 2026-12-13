// Модель таймлайна со слоями: данные проекта и операции редактирования. Без DOM и без WebGL — только чистая логика,
// поэтому её удобно проверять тестами, а правила те же, что на сервере (jclarity/pipeline/timeline.py).
//
//   project = {
//     media:   { [id]: {id, kind:'video'|'image'|'testcard', path, name, url, previewUrl, proxied, info, variant, width, height} },
//     layers:  [{id, name, visible, muted, opacity, blend, locked}]        // снизу вверх, как PipelineSpec.layers
//     clips:   [{id, layer, name, enabled, media, offset, start, dur, passes}]
//     masterPasses: [...]                                                   // общие проходы поверх композиции
//     seq:     {clip, layer, media}                                         // счётчики идентификаторов
//   }
//
// Правила: клипы одного слоя не пересекаются; клипы разных слоёв накладываются друг на друга. Всё в секундах.
// Проект — обычный JSON (без DOM-элементов): снимки для отмены делаются через JSON.stringify.

export const MIN_CLIP = 0.04;        // короче одного кадра при 24+ к/с — не клип
export const STILL_SECONDS = 5;      // длительность фото / тест-карты на таймлайне по умолчанию
export const BLEND_MODES = ['normal', 'add', 'screen', 'multiply'];
export const BLEND_LABELS = { normal: 'Обычный', add: 'Сложение', screen: 'Экран', multiply: 'Умножение' };
const EPS = 1e-6;

export const MIN_SCALE = 0.05;
export const MAX_SCALE = 10;
export const MIN_POS = -5;
export const MAX_POS = 5;
export const MIN_ROT = -360;
export const MAX_ROT = 360;
const r6 = v => Math.round(v * 1e6) / 1e6;
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
export const clampScale = v => r6(clamp(Number.isFinite(+v) ? +v : 1, MIN_SCALE, MAX_SCALE));
export const clampPos = v => r6(clamp(Number.isFinite(+v) ? +v : 0, MIN_POS, MAX_POS));
export const clampRot = v => r6(clamp(Number.isFinite(+v) ? +v : 0, MIN_ROT, MAX_ROT));

// ---------------------------------------------------------------------------------------------- создание --
export function createProject() {
  const p = { media: {}, layers: [], clips: [], masterPasses: [], seq: { clip: 1, layer: 1, media: 1 } };
  addLayer(p);
  return p;
}

export function cloneProject(p) { return JSON.parse(JSON.stringify(p)); }

/** Проект из сохранённого JSON: добирает недостающие поля и счётчики идентификаторов. */
export function normalizeProject(raw) {
  const p = { media: {}, layers: [], clips: [], masterPasses: [], seq: { clip: 1, layer: 1, media: 1 } };
  Object.assign(p, raw || {});
  p.media = p.media || {};
  p.layers = (p.layers || []).map(l => ({ id: l.id, name: l.name || '', visible: l.visible !== false, muted: !!l.muted, opacity: l.opacity ?? 1, blend: BLEND_MODES.includes(l.blend) ? l.blend : 'normal', locked: !!l.locked }));
  p.clips = (p.clips || []).map(c => ({ ...c, enabled: c.enabled !== false, scale: clampScale(c.scale ?? 1), x: clampPos(c.x ?? 0), y: clampPos(c.y ?? 0), rotation: clampRot(c.rotation ?? 0), passes: c.passes || [] }));
  p.masterPasses = p.masterPasses || [];
  if (!p.layers.length) addLayer(p);
  const maxN = (items, re) => items.reduce((m, x) => { const k = re.exec(x.id || x); return k ? Math.max(m, +k[1]) : m; }, 0);
  p.seq = {
    clip: Math.max(p.seq?.clip || 1, maxN(p.clips, /^clip_(\d+)$/) + 1),
    layer: Math.max(p.seq?.layer || 1, maxN(p.layers, /^layer_(\d+)$/) + 1),
    media: Math.max(p.seq?.media || 1, maxN(Object.keys(p.media), /^media_(\d+)$/) + 1),
  };
  return p;
}

export function registerMedia(p, media) {
  // Один и тот же файл не заводим дважды: ищем по пути (или по варианту тест-карты).
  const same = Object.values(p.media).find(m => m.kind === media.kind && (media.kind === 'testcard' ? m.variant === media.variant : m.path === media.path));
  if (same) { Object.assign(same, { ...media, id: same.id }); return same.id; }
  const id = `media_${p.seq.media++}`;
  p.media[id] = { ...media, id };
  return id;
}

export function mediaDuration(m) {
  return m && m.kind === 'video' ? (m.info && m.info.duration_sec) || 0 : Infinity;
}
export const isVideo = m => !!m && m.kind === 'video';
export const hasAudio = m => !!m && m.kind === 'video' && !!(m.info && m.info.has_audio);

// ------------------------------------------------------------------------------------------------ чтение --
export const clipEnd = c => c.offset + c.dur;
export const layerById = (p, id) => p.layers.find(l => l.id === id) || null;
export const layerIndex = (p, id) => p.layers.findIndex(l => l.id === id);
export const clipById = (p, id) => p.clips.find(c => c.id === id) || null;
export const mediaOf = (p, c) => p.media[c.media] || null;

/** Клипы слоя по возрастанию позиции. */
export function clipsOf(p, layerId) {
  return p.clips.filter(c => c.layer === layerId).sort((a, b) => a.offset - b.offset);
}

/** Клипы, попадающие в результат: включённые и лежащие на видимых слоях. */
export function renderedClips(p) {
  return p.clips.filter(c => c.enabled && layerById(p, c.layer)?.visible);
}

/** Длительность таймлайна. ``all`` — по всем клипам (для линейки в редакторе), иначе — только то, что экспортируется. */
export function totalDuration(p, { all = false } = {}) {
  const list = all ? p.clips : renderedClips(p);
  return list.reduce((m, c) => Math.max(m, clipEnd(c)), 0);
}

/** Клипы под позицией ``t`` снизу вверх — порядок наложения. */
export function activeClips(p, t) {
  const out = [];
  p.layers.forEach((layer, li) => {
    if (!layer.visible) return;
    for (const c of p.clips) {
      if (c.layer === layer.id && c.enabled && t >= c.offset - EPS && t < clipEnd(c) - EPS) out.push({ clip: c, layer, layerIndex: li, local: Math.max(0, t - c.offset) });
    }
  });
  return out;
}

/** Опорный клип — задаёт размер результата: самый ранний, при равенстве — самый нижний слой. */
export function referenceClip(p) {
  const list = renderedClips(p);
  if (!list.length) return null;
  return list.reduce((best, c) => {
    const bi = layerIndex(p, best.layer), ci = layerIndex(p, c.layer);
    return c.offset < best.offset - EPS || (Math.abs(c.offset - best.offset) <= EPS && ci < bi) ? c : best;
  });
}

/** Время источника, соответствующее позиции ``t`` на таймлайне. */
export const sourceTime = (c, t) => c.start + (t - c.offset);

// ------------------------------------------------------------------------------------------ идентификаторы --
const newClipId = p => `clip_${p.seq.clip++}`;
const newLayerId = p => `layer_${p.seq.layer++}`;

/** Глубокая копия проходов с новыми id (id проходов уникальны в пределах проекта, чтобы карточки не путались). */
export function clonePasses(p, passes, nextId) {
  return passes.map(x => ({ ...x, id: nextId(), params: JSON.parse(JSON.stringify(x.params || {})) }));
}

// ------------------------------------------------------------------------------------------------- слои --
export function addLayer(p, { index = null, name = '' } = {}) {
  const id = newLayerId(p);
  const used = new Set(p.layers.map(l => l.name));
  let n = p.layers.length + 1;
  while (!name && used.has(`V${n}`)) n++;
  const layer = { id, name: name || `V${n}`, visible: true, muted: false, opacity: 1, blend: 'normal', locked: false };
  if (index === null || index >= p.layers.length) p.layers.push(layer);
  else p.layers.splice(Math.max(0, index), 0, layer);
  return layer;
}

/** Удаляет слой вместе с его клипами. Последний слой удалить нельзя. Возвращает число удалённых клипов или -1. */
export function removeLayer(p, id) {
  if (p.layers.length <= 1 || !layerById(p, id)) return -1;
  const before = p.clips.length;
  p.clips = p.clips.filter(c => c.layer !== id);
  p.layers = p.layers.filter(l => l.id !== id);
  return before - p.clips.length;
}

/** Двигает слой по z-порядку: ``dir`` = +1 — выше (ближе к зрителю), −1 — ниже. */
export function moveLayer(p, id, dir) {
  const i = layerIndex(p, id), j = i + dir;
  if (i < 0 || j < 0 || j >= p.layers.length) return false;
  [p.layers[i], p.layers[j]] = [p.layers[j], p.layers[i]];
  return true;
}

// ------------------------------------------------------------------------------------------------- клипы --
/**
 * Создаёт клип и кладёт его на слой. ``offset = null`` — в конец слоя. Если место занято, соседние клипы раздвигаются.
 * @returns {object} клип
 */
export function addClip(p, { mediaId, layerId, offset = null, start = 0, dur = null, name = '', scale = 1, x = 0, y = 0, rotation = 0, passes = [] }) {
  const m = p.media[mediaId];
  if (!m) throw new Error(`Неизвестный источник ${mediaId}`);
  const layer = layerById(p, layerId) || p.layers[0];
  const total = mediaDuration(m);
  let length = dur ?? (isVideo(m) ? Math.max(MIN_CLIP, total - start) : STILL_SECONDS);
  if (Number.isFinite(total) && total > 0) length = Math.min(length, Math.max(MIN_CLIP, total - start));
  const clip = { id: newClipId(p), layer: layer.id, name: name || m.name || 'Клип', enabled: true, media: mediaId, offset: 0, start: r6(start), dur: r6(Math.max(MIN_CLIP, length)), scale: clampScale(scale), x: clampPos(x), y: clampPos(y), rotation: clampRot(rotation), passes };
  p.clips.push(clip);
  placeClip(p, clip, layer.id, offset === null ? layerEnd(p, layer.id, clip.id) : offset);
  return clip;
}

export function layerEnd(p, layerId, exceptId = null) {
  return clipsOf(p, layerId).filter(c => c.id !== exceptId).reduce((m, c) => Math.max(m, clipEnd(c)), 0);
}

/**
 * Кладёт клип на слой в позицию ``desired``. Уже лежащие клипы сдвигаются вправо ровно настолько, насколько нужно,
 * чтобы не пересекаться, а порядок определяется перетаскиванием «через соседа»: клип обгоняет соседа, когда его
 * передний край (в сторону движения) пересёк центр соседа. Так тянуть клип в самое начало слоя можно простым
 * движением до упора, а мелкие сдвиги внутри пропуска ничего не двигают.
 * Новый клип (или перенос с другого слоя) вставляется по положению своего центра.
 */
export function placeClip(p, clip, layerId, desired) {
  const orig = clip.layer === layerId ? clip.offset : null;   // где клип лежал до переноса (если на этом же слое)
  clip.layer = layerId;
  desired = Math.max(0, desired);
  const others = clipsOf(p, layerId).filter(c => c.id !== clip.id);
  const isBefore = n => {
    const nc = n.offset + n.dur / 2;
    if (orig === null) {
      const dc = desired + clip.dur / 2;
      return nc < dc - EPS || (Math.abs(nc - dc) <= EPS && n.offset <= desired + EPS);   // центры равны — решает левый край
    }
    // сосед слева от прежнего места: клип «обгоняет» его, когда левый край ушёл левее центра соседа
    if (n.offset < orig - EPS) return desired >= nc - EPS;
    // сосед справа: клип обгоняет его, когда правый край зашёл правее центра соседа
    return desired + clip.dur > nc + EPS;
  };
  const before = others.filter(isBefore);
  const after = others.filter(c => !isBefore(c));
  const prevEnd = before.reduce((m, c) => Math.max(m, clipEnd(c)), 0);
  clip.offset = r6(Math.max(desired, prevEnd));
  let cursor = clipEnd(clip);
  for (const c of after) {
    if (c.offset < cursor - EPS) c.offset = r6(cursor);
    cursor = clipEnd(c);
  }
}

/** Сжимает пропуски на слое: клипы идут подряд, первый остаётся на месте. */
export function closeGaps(p, layerId) {
  const list = clipsOf(p, layerId);
  let cursor = list.length ? list[0].offset : 0;
  for (const c of list) { c.offset = r6(cursor); cursor = clipEnd(c); }
}

/**
 * Режет клип в позиции ``t`` (время таймлайна) на два. Второй получает новый id и независимую копию проходов.
 * @returns {{a: object, b: object}|null} null, если точка слишком близко к краю
 */
export function splitClip(p, clipId, t, nextPassId) {
  const c = clipById(p, clipId);
  if (!c) return null;
  const local = t - c.offset;
  if (local < MIN_CLIP - EPS || local > c.dur - MIN_CLIP + EPS) return null;
  const b = { ...c, id: newClipId(p), offset: r6(c.offset + local), start: r6(c.start + local), dur: r6(c.dur - local), passes: nextPassId ? clonePasses(p, c.passes, nextPassId) : JSON.parse(JSON.stringify(c.passes)) };
  c.dur = r6(local);
  p.clips.splice(p.clips.indexOf(c) + 1, 0, b);
  return { a: c, b };
}

/** Режет все клипы из ``ids`` (или, если ``ids`` пуст, все разрешённые клипы), лежащие под позицией ``t``. */
export function splitAt(p, t, ids = [], nextPassId = null) {
  let targets = p.clips.filter(c => t > c.offset + MIN_CLIP - EPS && t < clipEnd(c) - MIN_CLIP + EPS && !layerById(p, c.layer)?.locked);
  if (ids.length) {
    const chosen = targets.filter(c => ids.includes(c.id));
    if (chosen.length) targets = chosen;
  }
  const out = [];
  for (const c of targets) { const r = splitClip(p, c.id, t, nextPassId); if (r) out.push(r); }
  return out;
}

/**
 * Обрезает край клипа до позиции ``t``. Начало двигает точку входа источника, конец — длительность.
 * Ограничения: соседний клип слоя, границы файла (видео не вытянуть за пределы), минимальная длительность.
 * @returns {number} фактическая новая позиция края
 */
export function trimClip(p, clipId, edge, t) {
  const c = clipById(p, clipId);
  if (!c) return t;
  const m = mediaOf(p, c);
  const total = mediaDuration(m);
  const others = clipsOf(p, c.layer).filter(x => x.id !== c.id);
  if (edge === 'start') {
    const prevEnd = others.filter(x => x.offset < c.offset + EPS).reduce((mx, x) => Math.max(mx, clipEnd(x)), 0);
    const lo = Math.max(prevEnd, c.offset - c.start);            // нельзя уйти левее начала файла
    const hi = clipEnd(c) - MIN_CLIP;
    const nt = clamp(t, lo, Math.max(lo, hi));
    const d = nt - c.offset;
    c.offset = r6(nt); c.start = r6(c.start + d); c.dur = r6(c.dur - d);
    return nt;
  }
  const next = others.filter(x => x.offset >= clipEnd(c) - EPS).reduce((mn, x) => Math.min(mn, x.offset), Infinity);
  const limitFile = Number.isFinite(total) && total > 0 ? c.offset + (total - c.start) : Infinity;
  const lo = c.offset + MIN_CLIP;
  const hi = Math.min(next, limitFile);
  const nt = clamp(t, lo, Math.max(lo, hi));
  c.dur = r6(nt - c.offset);
  return nt;
}

/**
 * Удаляет клипы. ``ripple`` — подтянуть следующие клипы того же слоя на освободившееся место.
 * @returns {number} сколько клипов удалено
 */
export function removeClips(p, ids, { ripple = false } = {}) {
  const set = new Set(ids);
  const doomed = p.clips.filter(c => set.has(c.id) && !layerById(p, c.layer)?.locked);
  if (!doomed.length) return 0;
  if (ripple) {
    const byLayer = new Map();
    for (const c of doomed) byLayer.set(c.layer, [...(byLayer.get(c.layer) || []), c]);
    for (const [layerId, gone] of byLayer) {
      // справа налево, чтобы сдвиги не накладывались
      for (const g of gone.sort((a, b) => b.offset - a.offset)) {
        for (const c of p.clips) if (c.layer === layerId && !set.has(c.id) && c.offset >= clipEnd(g) - EPS) c.offset = r6(Math.max(0, c.offset - g.dur));
      }
    }
  }
  const gone = new Set(doomed.map(c => c.id));
  p.clips = p.clips.filter(c => !gone.has(c.id));
  return doomed.length;
}

/** Копия клипа сразу за оригиналом. Проходы копируются, чтобы параметры можно было менять независимо. */
export function duplicateClip(p, clipId, nextPassId) {
  const c = clipById(p, clipId);
  if (!c) return null;
  const copy = { ...c, id: newClipId(p), passes: nextPassId ? clonePasses(p, c.passes, nextPassId) : JSON.parse(JSON.stringify(c.passes)) };
  p.clips.splice(p.clips.indexOf(c) + 1, 0, copy);
  placeClip(p, copy, c.layer, clipEnd(c));
  return copy;
}

/** Переносит клип на слой ``layerId`` в позицию ``offset`` (с раздвижением соседей). */
export function moveClip(p, clipId, layerId, offset) {
  const c = clipById(p, clipId);
  if (!c || !layerById(p, layerId)) return null;
  placeClip(p, c, layerId, offset);
  return c;
}

/** Точное задание позиции/длительности (поля инспектора). Возвращает фактические значения. */
export function setClipScale(p, clipId, scale) {
  const c = clipById(p, clipId);
  if (!c) return null;
  c.scale = clampScale(scale);
  return c.scale;
}

export function setClipPos(p, clipId, { x, y }) {
  const c = clipById(p, clipId);
  if (!c) return null;
  if (x !== undefined) c.x = clampPos(x);
  if (y !== undefined) c.y = clampPos(y);
  return { x: c.x ?? 0, y: c.y ?? 0 };
}

export function setClipRot(p, clipId, rotation) {
  const c = clipById(p, clipId);
  if (!c) return null;
  c.rotation = clampRot(rotation);
  return c.rotation;
}

export function setClipTiming(p, clipId, { offset, dur }) {
  const c = clipById(p, clipId);
  if (!c) return null;
  if (dur !== undefined) {
    const m = mediaOf(p, c);
    const total = mediaDuration(m);
    let d = Math.max(MIN_CLIP, dur);
    if (Number.isFinite(total) && total > 0) d = Math.min(d, Math.max(MIN_CLIP, total - c.start));
    c.dur = r6(d);
    const next = clipsOf(p, c.layer).filter(x => x.id !== c.id && x.offset >= c.offset - EPS).reduce((mn, x) => Math.min(mn, x.offset), Infinity);
    if (clipEnd(c) > next + EPS) c.dur = r6(Math.max(MIN_CLIP, next - c.offset));
  }
  if (offset !== undefined) placeClip(p, c, c.layer, offset);
  return { offset: c.offset, dur: c.dur };
}

// ------------------------------------------------------------------------------------------- привязка --
/** Моменты, к которым «прилипают» края клипов и плейхед: нуль, плейхед, концы всех клипов. */
export function snapPoints(p, { exclude = [], playhead = null } = {}) {
  const pts = new Set([0]);
  if (playhead !== null) pts.add(r6(playhead));
  for (const c of p.clips) {
    if (exclude.includes(c.id)) continue;
    pts.add(r6(c.offset)); pts.add(r6(clipEnd(c)));
  }
  return [...pts].sort((a, b) => a - b);
}

/** Ближайшая точка привязки в пределах ``threshold`` секунд или исходное значение. */
export function snapTo(t, points, threshold) {
  let best = t, dist = threshold;
  for (const x of points) { const d = Math.abs(x - t); if (d <= dist) { best = x; dist = d; } }
  return best;
}

// -------------------------------------------------------------------------------------- спецификация --
/** Источник клипа в формате PipelineSpec.input. */
export function clipInput(c, m, { fps = null } = {}) {
  if (m.kind === 'video') return { kind: 'auto', path: m.path, fps: fps || (m.info && m.info.fps) || 30, start_sec: r6(c.start), end_sec: r6(c.start + c.dur) };
  if (m.kind === 'image') return { kind: 'auto', path: m.path, fps: fps || 30, duration_sec: r6(c.dur), start_sec: r6(c.start) };
  return { kind: 'procedural', width: m.width || 1280, height: m.height || 720, fps: fps || 30, duration_sec: r6(c.dur), start_sec: r6(c.start), test_pattern: m.variant || 'colorbars' };
}

export function passesToSpec(passes) {
  return passes.filter(x => !x.missing).map(x => ({ id: x.id, shader_name: x.shader, enabled: x.enabled, params: x.params }));
}

/** Слои и клипы в формате PipelineSpec (для REST/MCP). ``only`` — выгрузить один клип отдельно (позиция 0, один слой). */
export function toSpecParts(p, { fps = null, only = null } = {}) {
  if (only) {
    const c = clipById(p, only);
    const m = mediaOf(p, c);
    return {
      layers: [{ id: 'layer_1', name: 'V1' }],
      clips: [{
        id: c.id, name: c.name, layer: 'layer_1', offset_sec: 0, enabled: true,
        ...(Math.abs((c.scale ?? 1) - 1) > 1e-4 ? { scale: clampScale(c.scale) } : {}),
        ...(Math.abs(c.x ?? 0) > 1e-4 ? { x: clampPos(c.x) } : {}),
        ...(Math.abs(c.y ?? 0) > 1e-4 ? { y: clampPos(c.y) } : {}),
        ...(Math.abs(c.rotation ?? 0) > 1e-4 ? { rotation: clampRot(c.rotation) } : {}),
        input: clipInput(c, m, { fps }), passes: passesToSpec(c.passes),
      }],
    };
  }
  return {
    layers: p.layers.map(l => ({ id: l.id, name: l.name, visible: l.visible, muted: l.muted, opacity: l.opacity, blend: l.blend, locked: l.locked })),
    clips: p.clips.map(c => ({
      id: c.id, name: c.name, enabled: c.enabled, layer: c.layer, offset_sec: r6(c.offset),
      ...(Math.abs((c.scale ?? 1) - 1) > 1e-4 ? { scale: clampScale(c.scale) } : {}),
      ...(Math.abs(c.x ?? 0) > 1e-4 ? { x: clampPos(c.x) } : {}),
      ...(Math.abs(c.y ?? 0) > 1e-4 ? { y: clampPos(c.y) } : {}),
      ...(Math.abs(c.rotation ?? 0) > 1e-4 ? { rotation: clampRot(c.rotation) } : {}),
      input: clipInput(c, mediaOf(p, c), { fps }), passes: passesToSpec(c.passes),
    })),
  };
}
