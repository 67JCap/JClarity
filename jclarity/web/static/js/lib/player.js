// Плеер таймлайна: единые часы, синхронизация видеоэлементов с позицией плейхеда, подгрузка источников
// и подача слоёв в WebGL-композитор (GLPreview.setFrame).
//
// Часы — по времени стены (requestAnimationFrame). Каждый воспроизводимый видеоклип ведёт свой <video>;
// если его время ушло от нужного больше чем на 0,3 с — мы его перематываем. На паузе элемент всегда стоит ровно
// на кадре плейхеда. Клипы, идущие подряд из одного файла без пропуска (то есть половинки нарезки), делят один
// <video> — поэтому воспроизведение через «разрез» не прерывается и не перематывается.

import { API } from './api.js';
import { loadImage, loadVideo } from './source.js';
import * as M from './timeline_model.js';

const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
const DRIFT = 0.3;        // допустимое расхождение видео и плейхеда при воспроизведении, с
const LOOKAHEAD = 3;      // за сколько секунд до старта подгружать следующий клип, с

/** clipId → ключ «непрерывного отрезка» (id первого клипа отрезка). Видеоклипы одного отрезка делят <video>. */
export function computeRuns(p) {
  const keys = new Map();
  for (const layer of p.layers) {
    let prev = null;
    for (const c of M.clipsOf(p, layer.id)) {
      if (!M.isVideo(p.media[c.media])) { prev = null; continue; }
      const contiguous = prev && prev.media === c.media
        && Math.abs(M.clipEnd(prev) - c.offset) < 1e-3 && Math.abs(prev.start + prev.dur - c.start) < 1e-3;
      keys.set(c.id, contiguous ? keys.get(prev.id) : c.id);
      prev = c;
    }
  }
  return keys;
}

export class Player {
  /**
   * @param {{previewer: GLPreview, getProject: () => object, onTime?: (t:number)=>void, onState?: (s:object)=>void,
   *          onProxy?: (media:object)=>void, onError?: (msg:string)=>void,
   *          onResize?: (size:{width:number,height:number,fps:number})=>void}} opts
   *   onResize вызывается после того, как холст композиции поменял размер (сменился опорный клип или предел разрешения):
   *   интерфейсу пора заново вписать canvas в окно просмотра.
   */
  constructor({ previewer, getProject, onTime, onState, onProxy, onError, onClearError, onResize }) {
    this.pv = previewer;
    this.getProject = getProject;
    this.onTime = onTime || (() => {});
    this.onState = onState || (() => {});
    this.onProxy = onProxy || (() => {});
    this.onError = onError || (() => {});
    this.onClearError = onClearError || (() => {});
    this.onResize = onResize || (() => {});
    this.time = 0;
    this.playing = false;
    this.loop = false;
    this.muted = false;
    this._last = 0;
    this._runs = new Map();
    this._videos = new Map();      // runKey → {el, src, url, promise, failed}
    this._images = new Map();      // url → {src, promise, failed}
    this._dirty = true;
    this._compKey = '';
    this._lastReportedTime = -1;
    this._loading = 0;
    previewer.opts.onFrame = now => this.tick(now);
  }

  // ------------------------------------------------------------------------------------- состояние --
  get project() { return this.getProject(); }
  get duration() { return M.totalDuration(this.project); }
  get fps() {
    const ref = M.referenceClip(this.project);
    const m = ref && this.project.media[ref.media];
    return (m && m.info && m.info.fps) || 30;
  }

  /** Проект изменился (клипы, слои, проходы, параметры): пересчитать отрезки, холст и перерисовать. */
  refresh() {
    const p = this.project;
    this._runs = computeRuns(p);
    this._syncComposition();
    this._release();
    this.time = clamp(this.time, 0, Math.max(0, this.duration));
    this._dirty = true;
    this.pv.markDirty();
  }

  /** Перерисовать без пересчёта структуры (например, подвинули ползунок параметра). */
  invalidate() { this._dirty = true; this.pv.markDirty(); }

  play() {
    const total = this.duration;
    if (total <= 0) return;
    if (this.time >= total - 0.02) this.time = 0;          // с конца — сначала
    this.playing = true;
    this._last = 0;
    this._dirty = true;
    this._emitState();
  }

  pause() {
    if (!this.playing) return;
    this.playing = false;
    this._dirty = true;
    this._emitState();
  }

  toggle() { this.playing ? this.pause() : this.play(); }

  seek(t) {
    this.time = clamp(t, 0, Math.max(0, this.duration));
    this._dirty = true;
    this._last = 0;
    this.pv.markDirty();
    this._reportTime(true);
  }

  step(frames) { this.seek(this.time + frames / this.fps); }

  setMuted(v) { this.muted = !!v; this._dirty = true; this._emitState(); }
  setLoop(v) { this.loop = !!v; this._emitState(); }

  _emitState() { this.onState({ playing: this.playing, loop: this.loop, muted: this.muted, loading: this._loading }); }

  _reportTime(force = false) {
    if (force || Math.abs(this.time - this._lastReportedTime) > 1e-4) {
      this._lastReportedTime = this.time;
      this.onTime(this.time);
    }
  }

  // ------------------------------------------------------------------------------------- холст ------
  _referenceSize() {
    const p = this.project;
    const ref = M.referenceClip(p);
    const m = ref && p.media[ref.media];
    if (!m) return { width: 1280, height: 720, fps: 30 };
    const w = m.kind === 'testcard' ? (m.width || 1280) : (m.info && m.info.width) || 1280;
    const h = m.kind === 'testcard' ? (m.height || 720) : (m.info && m.info.height) || 720;
    return { width: w, height: h, fps: (m.info && m.info.fps) || 30 };
  }

  _syncComposition() {
    const s = this._referenceSize();
    const key = `${s.width}x${s.height}@${this.pv.opts.maxDim}`;
    if (!this.pv.inComposition || key !== this._compKey) {
      this._compKey = key;
      this.pv.setComposition(s);
      this.onResize(s);
    }
  }

  // --------------------------------------------------------------------------------- источники ------
  _imageSource(url, media = null) {
    if (!url) return null;
    let e = this._images.get(url);
    if (!e) {
      e = { src: null, failed: false, promise: null };
      this._loading++;
      e.promise = loadImage(url)
        .catch(async err => {
          if (!media || media.kind !== 'image' || media.proxied || !media.path) throw err;
          const px = await API.proxy(media.path);
          media.previewUrl = px.url; media.proxied = true;
          this.onProxy(media);
          return loadImage(px.url);
        })
        .then(img => {
          e.src = { type: 'image', el: img, width: img.naturalWidth, height: img.naturalHeight, fps: 30 };
          this.onClearError();
        })
        .catch(err => { e.failed = true; this.onError(err.message); })
        .finally(() => { this._loading--; this._dirty = true; this.pv.markDirty(); this._emitState(); });
      this._images.set(url, e);
      this._emitState();
    }
    return e.src;
  }

  _videoSource(clip, media, runKey) {
    let e = this._videos.get(runKey);
    if (e && e.url !== media.previewUrl) { this._disposeVideo(e); this._videos.delete(runKey); e = null; }
    if (!e) {
      e = { el: null, src: null, url: media.previewUrl, failed: false, promise: null };
      this._videos.set(runKey, e);
      this._loading++;
      this._emitState();
      const open = url => loadVideo(url, { loop: false, muted: true });
      e.promise = open(media.previewUrl)
        .catch(async err => {
          // Браузер не открыл оригинал (ProRes, HEVC …) — делаем облегчённую копию и пробуем ещё раз.
          if (media.proxied) throw err;
          const px = await API.proxy(media.path);
          media.previewUrl = px.url; media.proxied = true; e.url = px.url;
          this.onProxy(media);
          return open(px.url);
        })
        .then(v => {
          e.el = v;
          v.addEventListener('seeked', () => { this.pv.invalidateClip(); this._dirty = true; });
          e.src = { type: 'video', el: v, width: v.videoWidth, height: v.videoHeight, fps: (media.info && media.info.fps) || 30 };
        })
        .catch(err => { e.failed = true; this.onError(`«${media.name}»: ${err.message}`); })
        .finally(() => { this._loading--; this._dirty = true; this.pv.markDirty(); this._emitState(); });
    }
    return e.src;
  }

  /** Источник кадров клипа или ``null``, если он ещё грузится / не открылся. Загрузка стартует сама. */
  sourceOf(clip) {
    const media = this.project.media[clip.media];
    if (!media) return null;
    if (media.kind === 'video') return this._videoSource(clip, media, this._runs.get(clip.id) || clip.id);
    const url = media.kind === 'testcard'
      ? API.testcardUrl(media.width || 1280, media.height || 720, media.variant || 'colorbars')
      : media.previewUrl;
    return this._imageSource(url, media);
  }

  _disposeVideo(e) {
    if (e.el) { try { e.el.pause(); e.el.removeAttribute('src'); e.el.load(); } catch { /* уже освобождён */ } }
  }

  /** Освобождает видео и картинки, которых больше нет в проекте. */
  _release() {
    const keys = new Set(this._runs.values());
    for (const [k, e] of this._videos) if (!keys.has(k)) { this._disposeVideo(e); this._videos.delete(k); }
    const urls = new Set();
    for (const c of this.project.clips) {
      const m = this.project.media[c.media];
      if (!m || m.kind === 'video') continue;
      urls.add(m.kind === 'testcard' ? API.testcardUrl(m.width || 1280, m.height || 720, m.variant || 'colorbars') : m.previewUrl);
    }
    for (const u of this._images.keys()) if (!urls.has(u)) this._images.delete(u);
  }

  /** Есть ли у клипа готовый к показу источник (для тестов и индикации). */
  isReady(clip) { return !!this.sourceOf(clip); }

  // ------------------------------------------------------------------------------------------ тик ------
  tick(now) {
    const p = this.project;
    const dt = this._last ? Math.min(0.25, Math.max(0, (now - this._last) / 1000)) : 0;
    this._last = now;
    const total = M.totalDuration(p);

    if (this.playing) {
      this.time += dt;
      if (total <= 0) { this.time = 0; this.pause(); }
      else if (this.time >= total - 1e-4) {
        if (this.loop) { this.time = 0; this._dirty = true; }
        else { this.time = Math.max(0, total - 1e-3); this.pause(); }
      }
    }
    this._reportTime();

    if (!this._dirty && !this.playing) return;
    this._dirty = false;

    const t = this.time;
    const active = M.activeClips(p, t);
    const activeIds = new Set(active.map(a => a.clip.id));
    const activeRuns = new Set();
    const layers = [];

    for (const a of active) {
      const { clip, layer, local } = a;
      const media = p.media[clip.media];
      const src = this.sourceOf(clip);
      if (src && src.type === 'video') {
        activeRuns.add(this._runs.get(clip.id) || clip.id);
        this._syncVideo(src.el, clip.start + local, layer.muted || !M.hasAudio(media));
      }
      const srcTime = clip.start + local;
      layers.push({
        id: layer.id, opacity: layer.opacity, blend: layer.blend,
        clip: src ? { id: clip.id, src, scale: clip.scale ?? 1, x: clip.x ?? 0, y: clip.y ?? 0, rotation: clip.rotation ?? 0, passes: this._passes(clip.passes), time: srcTime, frame: Math.floor(srcTime * (src.fps || 30)) } : null,
      });
    }

    // видео, которые сейчас не показываются, стоят на паузе; ближайшие клипы подгружаем заранее
    for (const [k, e] of this._videos) if (e.el && !activeRuns.has(k) && !e.el.paused) e.el.pause();
    if (this.playing) this._preload(p, t, activeIds);

    this.pv.setFrame({
      layers,
      master: { passes: this._passes(p.masterPasses), time: t, frame: Math.floor(t * this.fps) },
      animated: this.playing,
    });
  }

  _passes(list) {
    return list.map(x => ({ id: x.id, key: x.shader, enabled: x.enabled && !x.missing, params: x.params }));
  }

  _syncVideo(el, target, muted) {
    el.muted = this.muted || muted;
    const dur = Number.isFinite(el.duration) ? el.duration : Infinity;
    const tgt = clamp(target, 0, Math.max(0, dur - 0.001));
    if (this.playing) {
      el._jcTarget = undefined;
      if (Math.abs(el.currentTime - tgt) > DRIFT && !el.seeking) el.currentTime = tgt;
      if (el.paused && !el.seeking) el.play().catch(() => {});
    } else {
      if (!el.paused) el.pause();
      // Браузер «прилипает» currentTime к границе кадра, поэтому сравниваем не с ним, а с последней ЗАПРОШЕННОЙ позицией —
      // иначе перемотка зациклилась бы (seeked → перерисовка → снова перемотка).
      if (el._jcTarget === undefined || Math.abs(el._jcTarget - tgt) > 1e-4) {
        el._jcTarget = tgt;
        el.currentTime = tgt;
      }
    }
  }

  _preload(p, t, activeIds) {
    for (const layer of p.layers) {
      if (!layer.visible) continue;
      for (const c of M.clipsOf(p, layer.id)) {
        if (!c.enabled || activeIds.has(c.id) || c.offset < t || c.offset > t + LOOKAHEAD) continue;
        const src = this.sourceOf(c);
        if (src && src.type === 'video' && src.el.paused && Math.abs(src.el.currentTime - c.start) > 0.05 && !src.el.seeking) src.el.currentTime = c.start;
      }
    }
  }

  dispose() {
    this.pv.opts.onFrame = null;
    for (const e of this._videos.values()) this._disposeVideo(e);
    this._videos.clear();
    this._images.clear();
  }
}
