// WebSocket-клиент событий: hot reload шейдеров/интерфейса, прогресс заданий.
// Если сервер перезапустился (сменился boot_id) — страница перезагружается сама.

export class EventsClient {
  constructor({ url = `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws/events`, onStatus } = {}) {
    this.url = url;
    this.onStatus = onStatus || (() => {});
    this.handlers = new Map();
    this.bootId = null;
    this.hotReload = true;
    this.attempt = 0;
    this.ws = null;
    this.everConnected = false;
    this.stopped = false;
  }

  on(event, fn) {
    if (!this.handlers.has(event)) this.handlers.set(event, new Set());
    this.handlers.get(event).add(fn);
    return () => this.handlers.get(event).delete(fn);
  }

  connect() {
    if (this.stopped) return;
    let ws;
    try { ws = new WebSocket(this.url); } catch { return this._retry(); }
    this.ws = ws;
    ws.onopen = () => { this.attempt = 0; };
    ws.onmessage = ev => {
      let msg;
      try { msg = JSON.parse(ev.data); } catch { return; }
      if (msg.event === 'connected') {
        if (this.bootId && msg.boot_id !== this.bootId) {
          this.onStatus('reloading', msg);
          setTimeout(() => location.reload(), 150);
          return;
        }
        this.bootId = msg.boot_id;
        this.hotReload = !!msg.hot_reload;
        this.everConnected = true;
        this.onStatus('connected', msg);
      }
      this._dispatch(msg.event, msg);
      this._dispatch('*', msg);
    };
    ws.onclose = () => { this.onStatus(this.everConnected ? 'reconnecting' : 'down'); this._retry(); };
    ws.onerror = () => { try { ws.close(); } catch { /* уже закрыт */ } };
    clearInterval(this._ping);
    this._ping = setInterval(() => { if (ws.readyState === 1) ws.send('ping'); }, 20000);
  }

  _retry() {
    if (this.stopped) return;
    this.attempt += 1;
    const delay = Math.min(5000, 400 * 1.6 ** Math.min(this.attempt, 8));
    setTimeout(() => this.connect(), delay);
  }

  _dispatch(event, msg) {
    const set = this.handlers.get(event);
    if (set) for (const fn of [...set]) { try { fn(msg); } catch (e) { console.error('[events]', event, e); } }
  }

  stop() { this.stopped = true; clearInterval(this._ping); try { this.ws && this.ws.close(); } catch { /* ok */ } }
}

/** Подмена CSS «на лету» без перезагрузки страницы. */
export function hotSwapCss(file) {
  for (const link of document.querySelectorAll('link[rel="stylesheet"]')) {
    if (link.href.includes(file)) {
      const url = new URL(link.href);
      url.searchParams.set('v', Date.now());
      const fresh = link.cloneNode();
      fresh.href = url.toString();
      fresh.onload = () => link.remove();
      link.after(fresh);
    }
  }
}
