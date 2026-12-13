import assert from 'node:assert/strict';
import * as M from './timeline_model.mjs';

const near = (a, b, eps = 1e-6) => assert.ok(Math.abs(a - b) <= eps, `${a} ≉ ${b}`);
const vid = p => M.registerMedia(p, { kind: 'video', path: '/u/a.mp4', name: 'a.mp4', info: { duration_sec: 10, fps: 24, width: 320, height: 180, has_audio: true } });
const img = p => M.registerMedia(p, { kind: 'image', path: '/u/p.png', name: 'p.png', info: { width: 100, height: 100 } });

// 1) добавление подряд
{
  const p = M.createProject();
  const v = vid(p), i = img(p);
  const a = M.addClip(p, { mediaId: v, layerId: 'layer_1' });
  const b = M.addClip(p, { mediaId: i, layerId: 'layer_1' });
  near(a.offset, 0); near(a.dur, 10);
  near(b.offset, 10); near(b.dur, M.STILL_SECONDS);
  near(M.totalDuration(p), 15);
  assert.equal(Object.keys(p.media).length, 2);
  // тот же файл — тот же media
  assert.equal(vid(p), v);
}
// 2) нарезка видео
{
  const p = M.createProject(); const v = vid(p);
  const c = M.addClip(p, { mediaId: v, layerId: 'layer_1', start: 2, dur: 6, passes: [{ id: 'pass_1', shader: 'x.slang', enabled: true, params: { k: 1 } }] });
  let n = 100; const cut = M.splitClip(p, c.id, 3.5, () => `pass_${n++}`);
  assert.ok(cut);
  near(cut.a.dur, 3.5); near(cut.b.offset, 3.5); near(cut.b.start, 5.5); near(cut.b.dur, 2.5);
  assert.equal(p.clips.length, 2);
  assert.notEqual(cut.b.passes[0].id, cut.a.passes[0].id);
  cut.b.passes[0].params.k = 9; assert.equal(cut.a.passes[0].params.k, 1);
  // близко к краю — отказ
  assert.equal(M.splitClip(p, cut.a.id, 0.01), null);
  assert.equal(M.splitClip(p, cut.a.id, 3.49), null);
  near(M.totalDuration(p), 6);
}
// 3) разрезать всё под плейхедом на разных слоях; выбранные имеют приоритет
{
  const p = M.createProject(); const v = vid(p);
  const l2 = M.addLayer(p);
  const a = M.addClip(p, { mediaId: v, layerId: 'layer_1', dur: 4 });
  const b = M.addClip(p, { mediaId: v, layerId: l2.id, dur: 4, offset: 1 });
  assert.equal(M.splitAt(p, 2, []).length, 2);
  assert.equal(p.clips.length, 4);
  const q = M.createProject(); const vq = vid(q); const l2q = M.addLayer(q);
  const aq = M.addClip(q, { mediaId: vq, layerId: 'layer_1', dur: 4 });
  const bq = M.addClip(q, { mediaId: vq, layerId: l2q.id, dur: 4 });
  assert.equal(M.splitAt(q, 2, [bq.id]).length, 1);
  assert.equal(q.clips.length, 3);
}
// 4) заблокированный слой не режется и не удаляется
{
  const p = M.createProject(); const v = vid(p);
  const c = M.addClip(p, { mediaId: v, layerId: 'layer_1', dur: 4 });
  p.layers[0].locked = true;
  assert.equal(M.splitAt(p, 2, []).length, 0);
  assert.equal(M.removeClips(p, [c.id]), 0);
}
// 5) перестановка перетаскиванием через соседа (центр пересёк центр)
{
  const p = M.createProject(); const v = vid(p), i = img(p);
  const A = M.addClip(p, { mediaId: v, layerId: 'layer_1', dur: 2, name: 'A' });
  const B = M.addClip(p, { mediaId: v, layerId: 'layer_1', dur: 2, name: 'B' });
  const C = M.addClip(p, { mediaId: v, layerId: 'layer_1', dur: 2, name: 'C' });
  near(B.offset, 2); near(C.offset, 4);
  M.moveClip(p, B.id, 'layer_1', 0);        // B тянем в самое начало → B A C
  assert.deepEqual(M.clipsOf(p, 'layer_1').map(c => c.name), ['B', 'A', 'C']);
  near(B.offset, 0); near(A.offset, 2); near(C.offset, 4);
  M.moveClip(p, B.id, 'layer_1', 4.5);      // B за C → A C B
  assert.deepEqual(M.clipsOf(p, 'layer_1').map(c => c.name), ['A', 'C', 'B']);
}
// 6) перенос на другой слой — без пересечений; соседи раздвигаются
{
  const p = M.createProject(); const v = vid(p);
  const l2 = M.addLayer(p);
  const A = M.addClip(p, { mediaId: v, layerId: 'layer_1', dur: 3 });
  const X = M.addClip(p, { mediaId: v, layerId: l2.id, dur: 2, offset: 1 });
  M.moveClip(p, A.id, l2.id, 0.5);   // A на слое 2, пересекает X, X стоит правее центра A → X сдвигается
  assert.equal(A.layer, l2.id);
  assert.ok(M.clipEnd(A) <= X.offset + 1e-6, 'нет пересечения');
  for (const layer of p.layers) { const cs = M.clipsOf(p, layer.id); for (let k = 1; k < cs.length; k++) assert.ok(M.clipEnd(cs[k-1]) <= cs[k].offset + 1e-6); }
}
// 7) обрезка краёв
{
  const p = M.createProject(); const v = vid(p);
  const A = M.addClip(p, { mediaId: v, layerId: 'layer_1', start: 2, dur: 4, offset: 3 });
  const B = M.addClip(p, { mediaId: v, layerId: 'layer_1', start: 0, dur: 2, offset: 8 });
  // начало вправо: offset и start растут, длительность падает
  near(M.trimClip(p, A.id, 'start', 4), 4); near(A.offset, 4); near(A.start, 3); near(A.dur, 3);
  // начало влево: не дальше начала файла (start→0 ⇒ offset не меньше 4-3=1) и не за левого соседа
  near(M.trimClip(p, A.id, 'start', 0), 1); near(A.start, 0); near(A.offset, 1);
  // конец вправо: не дальше следующего клипа и не дальше конца файла
  near(M.trimClip(p, A.id, 'end', 100), 8); near(A.dur, 7);
  assert.ok(M.clipEnd(A) <= B.offset + 1e-6);
  // конец влево: минимум MIN_CLIP
  M.trimClip(p, A.id, 'end', 0); near(A.dur, M.MIN_CLIP);
  // фото вытягивается бесконечно
  const q = M.createProject(); const i = img(q);
  const P = M.addClip(q, { mediaId: i, layerId: 'layer_1' });
  M.trimClip(q, P.id, 'end', 60); near(P.dur, 60);
}
// 8) удаление: обычное и со сдвигом
{
  const p = M.createProject(); const v = vid(p);
  const A = M.addClip(p, { mediaId: v, layerId: 'layer_1', dur: 2 });
  const B = M.addClip(p, { mediaId: v, layerId: 'layer_1', dur: 2 });
  const C = M.addClip(p, { mediaId: v, layerId: 'layer_1', dur: 2 });
  M.removeClips(p, [B.id]); near(C.offset, 4);          // пропуск остаётся
  const q = M.createProject(); const vq = vid(q);
  const A2 = M.addClip(q, { mediaId: vq, layerId: 'layer_1', dur: 2 });
  const B2 = M.addClip(q, { mediaId: vq, layerId: 'layer_1', dur: 2 });
  const C2 = M.addClip(q, { mediaId: vq, layerId: 'layer_1', dur: 2 });
  M.removeClips(q, [B2.id], { ripple: true }); near(C2.offset, 2);
  near(M.totalDuration(q), 4);
}
// 9) дубликат и закрытие пропусков
{
  const p = M.createProject(); const v = vid(p);
  const A = M.addClip(p, { mediaId: v, layerId: 'layer_1', dur: 2 });
  const B = M.addClip(p, { mediaId: v, layerId: 'layer_1', dur: 2, offset: 5 });
  const D = M.duplicateClip(p, A.id); near(D.offset, 2); near(B.offset, 5);
  M.closeGaps(p, 'layer_1');
  assert.deepEqual(M.clipsOf(p, 'layer_1').map(c => c.offset), [0, 2, 4]);
}
// 10) активные клипы: порядок слоёв, скрытый слой, отключённый клип
{
  const p = M.createProject(); const v = vid(p);
  const l2 = M.addLayer(p);
  const a = M.addClip(p, { mediaId: v, layerId: 'layer_1', dur: 4 });
  const b = M.addClip(p, { mediaId: v, layerId: l2.id, dur: 2, offset: 1 });
  assert.deepEqual(M.activeClips(p, 1.5).map(x => x.clip.id), [a.id, b.id]);
  near(M.activeClips(p, 1.5)[1].local, 0.5);
  assert.deepEqual(M.activeClips(p, 3.5).map(x => x.clip.id), [a.id]);
  p.layers[1].visible = false; assert.deepEqual(M.activeClips(p, 1.5).map(x => x.clip.id), [a.id]);
  b.enabled = true; p.layers[1].visible = true; a.enabled = false; assert.deepEqual(M.activeClips(p, 1.5).map(x => x.clip.id), [b.id]);
  assert.equal(M.referenceClip(p).id, b.id);        // a выключен → опорный b
  near(M.totalDuration(p), 3);
}
// 11) слои: добавить/переставить/удалить
{
  const p = M.createProject(); const v = vid(p);
  const l2 = M.addLayer(p), l3 = M.addLayer(p);
  assert.deepEqual(p.layers.map(l => l.name), ['V1', 'V2', 'V3']);
  assert.ok(M.moveLayer(p, 'layer_1', +1)); assert.deepEqual(p.layers.map(l => l.id), ['layer_2', 'layer_1', 'layer_3']);
  assert.equal(M.moveLayer(p, 'layer_3', +1), false);
  M.addClip(p, { mediaId: v, layerId: l2.id, dur: 1 });
  assert.equal(M.removeLayer(p, l2.id), 1);
  assert.equal(p.clips.length, 0);
  const q = M.createProject(); assert.equal(M.removeLayer(q, 'layer_1'), -1);
}
// 12) привязка
{
  const p = M.createProject(); const v = vid(p);
  const A = M.addClip(p, { mediaId: v, layerId: 'layer_1', dur: 2 });
  const pts = M.snapPoints(p, { playhead: 3.3 });
  near(M.snapTo(1.96, pts, 0.1), 2); near(M.snapTo(3.25, pts, 0.1), 3.3); near(M.snapTo(2.5, pts, 0.1), 2.5);
  assert.ok(!M.snapPoints(p, { exclude: [A.id] }).includes(2));
}
// 13) спецификация и нормализация
{
  const p = M.createProject(); const v = vid(p), i = img(p);
  const tc = M.registerMedia(p, { kind: 'testcard', variant: 'gradient', name: 'Тест-карта', width: 1280, height: 720 });
  const l2 = M.addLayer(p); p.layers[1].opacity = 0.5; p.layers[1].blend = 'screen';
  M.addClip(p, { mediaId: v, layerId: 'layer_1', start: 1, dur: 3, passes: [{ id: 'pass_1', shader: 'a.slang', enabled: true, params: { x: 1 } }, { id: 'pass_2', shader: 'gone.slang', enabled: true, params: {}, missing: true }] });
  M.addClip(p, { mediaId: tc, layerId: l2.id, dur: 2, offset: 0.5 });
  M.addClip(p, { mediaId: i, layerId: l2.id, dur: 1, offset: 3 });
  const s = M.toSpecParts(p);
  assert.deepEqual(s.layers[1], { id: 'layer_2', name: 'V2', visible: true, muted: false, opacity: 0.5, blend: 'screen', locked: false });
  assert.deepEqual(s.clips[0].input, { kind: 'auto', path: '/u/a.mp4', fps: 24, start_sec: 1, end_sec: 4 });
  assert.equal(s.clips[0].passes.length, 1, 'потерянный шейдер не уходит в спецификацию');
  assert.deepEqual(s.clips[1].input, { kind: 'procedural', width: 1280, height: 720, fps: 30, duration_sec: 2, start_sec: 0, test_pattern: 'gradient' });
  assert.deepEqual(s.clips[2].input, { kind: 'auto', path: '/u/p.png', fps: 30, duration_sec: 1, start_sec: 0 });
  const one = M.toSpecParts(p, { only: p.clips[0].id });
  assert.equal(one.clips[0].offset_sec, 0); assert.equal(one.layers.length, 1);
  // JSON-снимок и нормализация возвращают тот же проект, счётчики не откатываются
  const back = M.normalizeProject(JSON.parse(JSON.stringify(p)));
  assert.equal(back.clips.length, 3); assert.ok(back.seq.clip > 3 && back.seq.layer > 2 && back.seq.media > 3);
  const extra = M.addClip(back, { mediaId: v, layerId: 'layer_1', dur: 1 });
  assert.ok(!p.clips.some(c => c.id === extra.id));
}
// 14) точное задание времени
{
  const p = M.createProject(); const v = vid(p);
  const A = M.addClip(p, { mediaId: v, layerId: 'layer_1', dur: 4 });
  const B = M.addClip(p, { mediaId: v, layerId: 'layer_1', dur: 2, offset: 6 });
  const r = M.setClipTiming(p, A.id, { dur: 99 });
  near(r.dur, 6);   // дальше упирается в B (B.offset=6; A.offset=0), а длина файла 10 — берём меньшее
  M.setClipTiming(p, A.id, { dur: 0.001 }); near(A.dur, M.MIN_CLIP);
}
console.log('model: all assertions passed');
