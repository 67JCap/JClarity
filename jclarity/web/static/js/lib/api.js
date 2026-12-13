// Тонкая обёртка над REST API JClarity.

export class ApiError extends Error {
  constructor(message, status, detail) { super(message); this.status = status; this.detail = detail; }
}

function explain(detail, fallback) {
  if (!detail) return fallback;
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) return detail.map(d => (d && d.msg ? `${(d.loc || []).slice(1).join('.')}: ${d.msg}` : String(d))).join('; ');
  if (detail.errors) return detail.errors.join('; ');
  return JSON.stringify(detail);
}

export async function api(path, { method = 'GET', body, signal } = {}) {
  const opts = { method, signal, headers: {} };
  if (body !== undefined) { opts.body = JSON.stringify(body); opts.headers['Content-Type'] = 'application/json'; }
  let res;
  try { res = await fetch(path, opts); }
  catch (e) { throw new ApiError('Нет связи с сервером JClarity. Он перезапускается или остановлен?', 0, null); }
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = text; }
  if (!res.ok) throw new ApiError(explain(data && data.detail, `Ошибка ${res.status}`), res.status, data && data.detail);
  return data;
}

/** Загрузка файла с индикатором прогресса. */
export function upload(path, file, onProgress, fieldName = 'file') {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    const form = new FormData();
    form.append(fieldName, file, file.name);
    xhr.open('POST', path);
    xhr.upload.onprogress = e => { if (e.lengthComputable && onProgress) onProgress(e.loaded / e.total); };
    xhr.onerror = () => reject(new ApiError('Не удалось отправить файл на сервер.', 0, null));
    xhr.onload = () => {
      let data = null;
      try { data = JSON.parse(xhr.responseText); } catch { /* не JSON */ }
      if (xhr.status >= 200 && xhr.status < 300) resolve(data);
      else reject(new ApiError(explain(data && data.detail, `Ошибка ${xhr.status}`), xhr.status, data && data.detail));
    };
    xhr.send(form);
  });
}

export const API = {
  capabilities: () => api('/api/capabilities'),
  shaders: () => api('/api/shaders'),
  shader: name => api(`/api/shaders/${encodeURIComponent(name)}`),
  compile: (source, language = 'slang') => api('/api/shaders/compile', { method: 'POST', body: { source, language } }),
  saveShader: (name, source, language) => api('/api/shaders/save', { method: 'POST', body: { name, source, language, overwrite: true } }),
  deleteShader: name => api(`/api/shaders/${encodeURIComponent(name)}`, { method: 'DELETE' }),
  templates: () => api('/api/templates'),
  uploadMedia: (file, onProgress) => upload('/api/media/upload', file, onProgress),
  uploadShader: file => upload('/api/shaders/upload', file, null, 'files'),
  proxy: path => api('/api/media/proxy', { method: 'POST', body: { path } }),
  createJob: spec => api('/api/jobs', { method: 'POST', body: spec }),
  job: id => api(`/api/jobs/${id}`),
  cancelJob: id => api(`/api/jobs/${id}/cancel`, { method: 'POST' }),
  outputs: () => api('/api/outputs'),
  deleteOutput: name => api(`/api/outputs/${encodeURIComponent(name)}`, { method: 'DELETE' }),
  pipelines: () => api('/api/pipelines'),
  pipeline: name => api(`/api/pipelines/${encodeURIComponent(name)}`),
  savePipeline: (name, spec) => api(`/api/pipelines/${encodeURIComponent(name)}`, { method: 'PUT', body: spec }),
  deletePipeline: name => api(`/api/pipelines/${encodeURIComponent(name)}`, { method: 'DELETE' }),
  mcpInfo: () => api('/api/mcp/info'),
  testcardUrl: (w, h, variant = 'colorbars') => `/api/media/testcard?w=${w}&h=${h}&variant=${variant}`,
};
