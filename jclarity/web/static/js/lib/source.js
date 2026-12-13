// Загрузка источников (изображение/видео), классификация файлов и drag & drop.

const IMAGE_EXT = new Set(['.png', '.jpg', '.jpeg', '.jfif', '.webp', '.bmp', '.gif', '.tif', '.tiff', '.avif', '.heic', '.heif', '.ico']);
const VIDEO_EXT = new Set(['.mp4', '.m4v', '.mov', '.mkv', '.webm', '.avi', '.wmv', '.flv', '.mpg', '.mpeg', '.ts', '.mts', '.m2ts', '.ogv', '.3gp', '.mxf', '.qt']);
const SHADER_EXT = new Set(['.slang', '.glsl', '.frag', '.fs']);

export const ACCEPT_ATTR = 'image/*,video/*,.slang,.glsl,.json,.mov,.mkv,.avi,.mts,.m2ts,.mxf,.tif,.tiff,.heic,.avif';

export function extOf(name) {
  const i = name.lastIndexOf('.');
  return i < 0 ? '' : name.slice(i).toLowerCase();
}

/** Предварительная классификация по MIME/расширению (окончательный тип определяет сервер по содержимому). */
export function classifyFile(file) {
  const type = (file.type || '').toLowerCase();
  const ext = extOf(file.name || '');
  if (SHADER_EXT.has(ext)) return 'shader';
  if (ext === '.json' || type === 'application/json') return 'pipeline';
  if (type.startsWith('video/')) return 'video';
  if (type.startsWith('image/')) return 'image';
  if (VIDEO_EXT.has(ext)) return 'video';
  if (IMAGE_EXT.has(ext)) return 'image';
  return 'unknown';
}

export const KIND_LABEL = { image: 'Изображение', video: 'Видео', shader: 'Шейдер', pipeline: 'Пайплайн', unknown: 'Неизвестно' };

export function loadImage(url) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.crossOrigin = 'anonymous';
    img.decoding = 'sync';
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error('Браузер не смог показать это изображение.'));
    img.src = url;
  });
}

export function loadVideo(url, { loop = true, muted = true } = {}) {
  return new Promise((resolve, reject) => {
    const v = document.createElement('video');
    v.muted = muted; v.loop = loop; v.playsInline = true; v.preload = 'auto'; v.crossOrigin = 'anonymous';
    let done = false;
    const fail = msg => { if (!done) { done = true; reject(new Error(msg)); } };
    const timer = setTimeout(() => fail('Видео не загрузилось за 20 секунд.'), 20000);
    v.onloadeddata = () => {
      if (done) return;
      if (!v.videoWidth) return fail('Браузер не может декодировать видеопоток этого файла.');
      done = true; clearTimeout(timer); resolve(v);
    };
    v.onerror = () => { clearTimeout(timer); fail('Браузер не может воспроизвести этот видеофайл.'); };
    v.src = url;
    v.load();
  });
}

/**
 * Drag & drop на всё окно + вставка из буфера обмена (Ctrl+V).
 * @param {{overlay: HTMLElement, onFiles: (files: File[]) => void}} opts
 */
export function installDropZone({ overlay, onFiles }) {
  let depth = 0;
  const hasFiles = e => !!e.dataTransfer && [...(e.dataTransfer.types || [])].includes('Files');
  const hide = () => { depth = 0; overlay.classList.remove('show'); };
  window.addEventListener('dragenter', e => { if (!hasFiles(e)) return; e.preventDefault(); depth++; overlay.classList.add('show'); });
  window.addEventListener('dragover', e => { if (!hasFiles(e)) return; e.preventDefault(); e.dataTransfer.dropEffect = 'copy'; });
  window.addEventListener('dragleave', e => {
    if (!hasFiles(e)) return;
    depth = Math.max(0, depth - 1);
    if (depth === 0 || e.relatedTarget === null) hide();
  });
  window.addEventListener('drop', e => {
    if (!hasFiles(e)) return;
    e.preventDefault(); hide();
    const files = [...e.dataTransfer.files];
    if (files.length) onFiles(files);
  });
  window.addEventListener('dragend', hide);
  window.addEventListener('keydown', e => { if (e.key === 'Escape') hide(); });
  window.addEventListener('paste', e => {
    const t = e.target;
    if (t && (t.tagName === 'TEXTAREA' || t.tagName === 'INPUT') && !(t.type === 'file')) return; // не перехватываем вставку текста
    const files = [...((e.clipboardData && e.clipboardData.files) || [])];
    if (files.length) { e.preventDefault(); onFiles(files); }
  });
}
