// Общая логика источников для студии и песочницы: загрузка на сервер, прокси-превью, подача в рендерер.

import { API } from './api.js';
import { loadImage, loadVideo } from './source.js';

/**
 * Загружает файл на сервер (тип определяется по содержимому) и при необходимости готовит прокси для браузера.
 * @returns {Promise<object>} дескриптор файла: {path, name, kind, info, url, previewUrl, proxied}
 */
export async function uploadMedia(file, { onProgress, onStatus } = {}) {
  const res = await API.uploadMedia(file, onProgress);
  const f = { ...res, previewUrl: res.url, proxied: false };
  if (res.needs_proxy) {
    onStatus && onStatus('proxy');
    try {
      const px = await API.proxy(res.path);
      f.previewUrl = px.url; f.proxied = true;
    } catch (e) { f.proxyError = e.message; }
  }
  return f;
}

/**
 * Подаёт источник в GLPreview.
 * @param {GLPreview} previewer
 * @param {{mode:'testcard'|'file', variant?:string, file?:object}} src
 * @returns {Promise<HTMLVideoElement|null>} видеоэлемент, если источник — видео
 */
export async function loadSource(previewer, src, { onStatus } = {}) {
  const attempt = async () => {
    if (src.mode !== 'file' || !src.file) {
      const img = await loadImage(API.testcardUrl(1280, 720, src.variant || 'colorbars'));
      previewer.setSource({ type: 'image', el: img, width: img.naturalWidth, height: img.naturalHeight, fps: 30 });
      return null;
    }
    if (src.file.kind === 'image') {
      const img = await loadImage(src.file.previewUrl);
      previewer.setSource({ type: 'image', el: img, width: img.naturalWidth, height: img.naturalHeight, fps: 30 });
      return null;
    }
    const v = await loadVideo(src.file.previewUrl);
    previewer.setSource({ type: 'video', el: v, width: v.videoWidth, height: v.videoHeight, fps: src.file.info.fps || 30 });
    v.play().catch(() => {});
    return v;
  };
  try {
    return await attempt();
  } catch (e) {
    // Браузер не смог открыть оригинал (ProRes, HEVC, TIFF …) — создаём прокси и пробуем ещё раз.
    if (src.mode === 'file' && src.file && !src.file.proxied) {
      onStatus && onStatus('proxy');
      const px = await API.proxy(src.file.path);
      src.file.previewUrl = px.url; src.file.proxied = true;
      return attempt();
    }
    throw e;
  }
}
