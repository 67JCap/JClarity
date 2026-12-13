"""Браузерные тесты студии (Playwright + Chromium): реальный WebGL2, таймлайн со слоями, drag & drop,
паритет с серверным рендером, сессия, экспорт, hot reload.

Запуск:  pip install playwright && playwright install chromium && pytest -m browser
Флаги swiftshader включают программный WebGL2 в окружениях без GPU (CI/контейнеры).
"""

from __future__ import annotations

import base64
import io
import json
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from tests.conftest import ffprobe_json

pytestmark = [pytest.mark.browser, pytest.mark.slang, pytest.mark.gpu]

ARGS = ["--use-angle=swiftshader", "--use-gl=angle", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"]
VIEW_MODES = ["result", "source", "split", "diff", "alpha", "uv"]       # клавиши 1…6

READ_RESULT = """() => { const r = window.__jc.previewer.readResult(); const d = r.data; let s = '';
  for (let i = 0; i < d.length; i += 0x8000) s += String.fromCharCode.apply(null, d.subarray(i, i + 0x8000));
  return {w: r.w, h: r.h, b64: btoa(s)}; }"""
FRAME_HASH = """() => { const d = window.__jc.previewer.readResult().data; let h = 0;
  for (let i = 0; i < d.length; i += 97) h = (h * 31 + d[i]) | 0; return h; }"""
DROP = """async ({name, type, b64}) => { const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
  const dt = new DataTransfer(); dt.items.add(new File([bytes], name, {type}));
  for (const t of ['dragenter', 'dragover', 'drop']) window.dispatchEvent(new DragEvent(t, {dataTransfer: dt, bubbles: true, cancelable: true})); }"""
CLIPS = """() => { const p = window.__jc.state.project; return p.clips.map(c => ({id: c.id, layer: c.layer, name: c.name, enabled: c.enabled,
  offset: Math.round(c.offset * 1000) / 1000, start: Math.round(c.start * 1000) / 1000, dur: Math.round(c.dur * 1000) / 1000,
  kind: p.media[c.media].kind, passes: c.passes.map(x => x.shader)})); }"""
LAYERS = """() => window.__jc.state.project.layers.map(l => ({id: l.id, name: l.name, visible: l.visible, muted: l.muted,
  locked: l.locked, opacity: l.opacity, blend: l.blend}))"""
SOURCES_READY = """() => { const J = window.__jc; return J.model.activeClips(J.state.project, J.player.time).every(a => J.player.isReady(a.clip)); }"""


# ------------------------------------------------------------------------------------------------ фикстуры ----
@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        try:
            b = p.chromium.launch(args=ARGS)
        except Exception as exc:  # браузер не установлен
            pytest.skip(f"Chromium недоступен: {exc}")
        yield b
        b.close()


def _answer_dialog(d):
    d.accept(d.default_value) if d.type == "prompt" else d.accept()


@pytest.fixture()
def page(browser):
    pg = browser.new_page(viewport={"width": 1500, "height": 850})
    pg.set_default_timeout(60000)
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(f"pageerror: {e}"))
    pg.on("console", lambda m: pg.errors.append(f"console.error: {m.text}") if m.type == "error" and "GPU stall" not in m.text else None)
    pg.on("dialog", _answer_dialog)
    yield pg
    pg.close()


@pytest.fixture(scope="module")
def extra_videos(tmp_path_factory) -> dict[str, Path]:
    """Ролики с другим содержимым (чтобы различать кадры) и вертикальный."""
    from jclarity.tools_locator import find_ffmpeg

    ff = find_ffmpeg()
    d = tmp_path_factory.mktemp("extra_video")
    out = {"mandel": d / "mandel.mp4", "portrait": d / "portrait.mp4"}
    subprocess.run([ff, "-y", "-v", "error", "-f", "lavfi", "-i", "mandelbrot=size=320x180:rate=24", "-t", "1", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(out["mandel"])], check=True)
    subprocess.run([ff, "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=180x320:rate=24:duration=1", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(out["portrait"])], check=True)
    return out


# ------------------------------------------------------------------------------------------- помощники ----
def pixel_stats(page):
    r = page.evaluate(READ_RESULT)
    arr = np.frombuffer(base64.b64decode(r["b64"]), dtype=np.uint8).reshape(r["h"], r["w"], 4)
    lum = arr[..., :3].mean(axis=2)
    return arr, float(lum.mean()), float((lum > 8).mean())


def browser_rgb(page) -> np.ndarray:
    """Кадр браузера как RGB «поверх чёрного» — так же, как серверный предпросмотр."""
    arr = pixel_stats(page)[0][::-1].astype(np.float32)
    return np.rint(arr[..., :3] * (arr[..., 3:4] / 255.0)).astype(np.int16)


def server_rgb(base: str, spec: dict, t: float) -> np.ndarray:
    req = urllib.request.Request(f"{base}/api/pipeline/preview?time_sec={t}&max_dim=2048&compare=false", data=json.dumps(spec).encode(), headers={"Content-Type": "application/json"})
    return np.asarray(Image.open(io.BytesIO(urllib.request.urlopen(req, timeout=120).read())).convert("RGB"), dtype=np.int16)


def open_studio(page, base, path="/"):
    page.goto(base + path)
    page.wait_for_function("window.__jc && window.__jc.state.ready", timeout=60000)
    page.wait_for_timeout(500)


def drop(page, path: Path, mime=""):
    page.evaluate(DROP, {"name": path.name, "type": mime, "b64": base64.b64encode(path.read_bytes()).decode()})


def add_file(page, path: Path, mime=""):
    """Бросает файл в окно и ждёт, пока он станет клипом и загрузка завершится."""
    drop(page, path, mime)
    page.wait_for_function(
        "(n) => { const p = window.__jc.state.project; return p.clips.some(c => p.media[c.media].name === n) && document.querySelector('#uploadProgress').hidden; }",
        arg=path.name, timeout=60000)
    page.wait_for_timeout(300)


def clips(page) -> list[dict]:
    return page.evaluate(CLIPS)


def seek(page, t: float):
    """Ставит плейхед и ждёт, пока загрузятся источники всех клипов под ним."""
    page.evaluate("t => { const pl = window.__jc.player; pl.pause(); pl.seek(t); }", t)
    page.wait_for_function(SOURCES_READY, timeout=30000)
    page.wait_for_timeout(250)


def frame_changed(page, previous: int | None, timeout_ms=8000) -> int:
    """Кадр видео после перемотки приходит асинхронно: ждём, пока хэш кадра станет стабильным и (если задан) отличным от прежнего."""
    deadline = page.evaluate("() => performance.now()") + timeout_ms
    last = None
    while page.evaluate("() => performance.now()") < deadline:
        h = page.evaluate(FRAME_HASH)
        if h == last and (previous is None or h != previous):
            return h
        last = h
        page.wait_for_timeout(200)
    raise AssertionError("кадр не обновился после перемотки")


def fit_timeline(page):
    page.click("#btnFit")
    page.wait_for_timeout(300)


def drag(page, x0, y0, x1, y1, steps=14):
    page.mouse.move(x0, y0)
    page.mouse.down()
    page.mouse.move(x0 + (x1 - x0) * 0.2, y0, steps=3)
    page.mouse.move(x1, y1, steps=steps)
    page.mouse.up()
    page.wait_for_timeout(250)


def run_job(page, timeout=180000) -> dict:
    """Нажимает «Обработать и сохранить» и ждёт именно НОВОЕ задание (прежнее остаётся в state.job до создания нового)."""
    old = page.evaluate("() => window.__jc.state.job && window.__jc.state.job.id")
    page.click("#btnRun")
    page.wait_for_function("(old) => { const j = window.__jc.state.job; return j && j.id !== old && ['done', 'error', 'cancelled'].includes(j.status); }", arg=old, timeout=timeout)
    return page.evaluate("() => window.__jc.state.job")


def toasts(page) -> list[str]:
    return page.evaluate("() => [...document.querySelectorAll('.toast')].map(t => t.innerText.replace(/\\n/g, ' | '))")


# ================================================================================================ основа ====
def test_studio_renders_and_has_no_errors(page, live_server):
    open_studio(page, live_server)
    _arr, mean, nonblack = pixel_stats(page)
    assert mean > 40 and nonblack > 0.5, f"кадр чёрный: mean={mean}, nonblack={nonblack}"
    assert "Slang" in page.inner_text("#chipSlang") and "Hot Reload" in page.inner_text("#chipHot")
    assert page.locator(".pass").count() == 1 and page.locator("button.fmt-chip").count() >= 16
    # таймлайн: один слой и одна заглушка-тест-карта с цепочкой по умолчанию
    assert page.locator(".tl-head").count() == 1 and page.locator(".tl-clip").count() == 1
    c = clips(page)
    assert len(c) == 1 and c[0]["kind"] == "testcard" and c[0]["passes"] == ["film_grade.slang"]
    assert page.evaluate("() => window.__jc.player.duration") == 5
    assert page.errors == []


def test_sandbox_never_goes_black(page, live_server):
    page.goto(live_server + "/sandbox?shader=film_grade.slang")
    page.wait_for_function("window.__jc && window.__jc.state.compile && window.__jc.state.compile.success", timeout=60000)
    page.wait_for_timeout(800)
    assert pixel_stats(page)[2] > 0.5

    # 1) ломаем шейдер: показывается последняя рабочая версия + ошибка с позицией
    page.evaluate("() => { const ed = window.__jc.editor; ed.value = ed.value.replace('return', 'retur n'); ed.ta.dispatchEvent(new Event('input')); }")
    page.wait_for_function("window.__jc.state.compile && !window.__jc.state.compile.success", timeout=30000)
    page.wait_for_timeout(500)
    assert pixel_stats(page)[2] > 0.5
    assert page.locator(".ed-squiggle").count() >= 1 and "Ошибок" in page.inner_text("#chipCompile")
    assert "строка" in page.inner_text("#banners")

    # 2) шейдер, который ни разу не компилировался: показывается оригинал, а не чёрный экран
    page.evaluate("() => { window.__jc.previewer.removeShader('sandbox'); window.__jc.state.hadGood = false; const ed = window.__jc.editor; ed.value = 'not a shader'; ed.ta.dispatchEvent(new Event('input')); }")
    page.wait_for_function("window.__jc.state.compile && !window.__jc.state.compile.success && window.__jc.state.compile.diagnostics.length", timeout=30000)
    page.wait_for_timeout(500)
    assert pixel_stats(page)[2] > 0.5
    assert page.errors == []


def test_all_debug_modes_draw_something(page, live_server):
    page.goto(live_server + "/sandbox?shader=film_grade.slang")
    page.wait_for_function("window.__jc && window.__jc.state.compile && window.__jc.state.compile.success", timeout=60000)
    page.wait_for_timeout(800)
    for mode in ("source", "split", "diff", "alpha", "uv", "result"):
        page.select_option("#viewSelect", mode)
        page.wait_for_timeout(350)
        im = np.asarray(Image.open(io.BytesIO(page.locator("#glCanvas").screenshot())).convert("RGB"))
        assert im.max() > 20, f"режим {mode} дал чёрный кадр"
    assert page.errors == []


def test_studio_view_modes_draw_something(page, live_server):
    """Шесть режимов просмотра (клавиши 1…6) работают и в режиме слоёв — с композитом из нескольких клипов."""
    open_studio(page, live_server)
    page.evaluate("async () => { await window.__jc.actions.addTestcard(); window.__jc.player.seek(0); }")
    for i, mode in enumerate(VIEW_MODES, 1):
        page.keyboard.press(f"Digit{i}")
        page.wait_for_function("(m) => window.__jc.state.view === m", arg=mode)
        page.wait_for_timeout(350)
        im = np.asarray(Image.open(io.BytesIO(page.locator("#glCanvas").screenshot())).convert("RGB"))
        assert im.max() > 20, f"режим {mode} дал чёрный кадр"
    assert page.errors == []


# ================================================================================ файлы → клипы ====
@pytest.mark.ffmpeg
def test_drag_and_drop_detects_type_by_content(page, live_server, media):
    open_studio(page, live_server)

    def selected_media():
        return page.evaluate("() => { const J = window.__jc, p = J.state.project; const c = p.clips.find(x => J.state.selection.has(x.id)); return p.media[c.media]; }")

    def kind_after(path, mime, expect):
        add_file(page, path, mime)
        assert selected_media()["kind"] == expect

    kind_after(media["png_as_mp4"], "video/mp4", "image")                 # PNG под видом .mp4
    assert page.evaluate("() => window.__jc.state.exp.format") == "png"   # формат экспорта выбран автоматически
    assert len(clips(page)) == 1                                          # первый файл заменил заглушку-тест-карту
    kind_after(media["jpeg_rotated"], "image/jpeg", "image")
    assert [selected_media()["info"]["width"], selected_media()["info"]["height"]] == [180, 320]
    kind_after(media["video_video_named_png"], "image/png", "video")      # видео под видом .png
    assert page.evaluate("() => window.__jc.state.exp.format") == "mp4"   # на таймлайне движение → формат-ролик
    assert [c["kind"] for c in clips(page)] == ["image", "image", "video"]

    before = [c["id"] for c in clips(page)]
    drop(page, media["garbage"])
    page.wait_for_function("() => [...document.querySelectorAll('.toast')].some(t => t.innerText.includes('Не удалось загрузить'))", timeout=15000)
    assert [c["id"] for c in clips(page)] == before                       # отклонённый файл не ломает проект
    assert [e for e in page.errors if "415" not in e] == []               # 415 на мусорный файл — ожидаемый ответ сервера


@pytest.mark.ffmpeg
def test_dropped_files_become_clips_one_after_another(page, live_server, media):
    open_studio(page, live_server)
    assert clips(page)[0]["kind"] == "testcard"
    add_file(page, media["video"], "video/mp4")
    c = clips(page)
    assert len(c) == 1 and c[0]["kind"] == "video", "первый файл заменяет заглушку"
    assert c[0]["passes"] == ["film_grade.slang"], "…и наследует её цепочку шейдеров"
    add_file(page, media["png"], "image/png")
    c = clips(page)
    assert [x["kind"] for x in c] == ["video", "image"]
    assert c[1]["layer"] == c[0]["layer"] and c[1]["offset"] == pytest.approx(c[0]["dur"], abs=1e-3), "следующий файл встаёт сразу за предыдущим"
    assert c[1]["passes"] == []
    assert page.evaluate("() => window.__jc.player.duration") == pytest.approx(c[0]["dur"] + c[1]["dur"], abs=1e-3)
    assert page.locator("#mediaList .media-item").count() >= 2 and page.locator(".tl-clip").count() == 2
    assert page.errors == []


def test_drop_shader_file_adds_pass_to_the_selected_clip(page, live_server, shaders_dir):
    open_studio(page, live_server)
    drop(page, shaders_dir / "duotone.glsl")
    page.wait_for_function("() => window.__jc.state.project.clips[0].passes.length === 2", timeout=30000)
    passes = clips(page)[0]["passes"]
    assert passes[0].startswith("duotone") and passes[1] == "film_grade.slang"      # новый проход встаёт первым; файл с тем же именем сервер не затирает
    assert len(clips(page)) == 1


# ======================================================================== паритет с серверным рендером ====
@pytest.mark.parametrize("shader,tolerance", [("passthrough.slang", 0), ("crt_retro.slang", 3), ("edge_neon.slang", 2)])
def test_browser_preview_matches_server_render(page, live_server, shader, tolerance):
    """Паритет: тот же конвейер, отрисованный WebGL2 (браузер) и ModernGL (сервер), совпадает попиксельно."""
    open_studio(page, live_server)
    spec = {"name": "parity", "input": {"kind": "procedural", "width": 1280, "height": 720, "test_pattern": "colorbars"},
            "passes": [{"id": "p", "shader_name": shader}], "export": {"format": "png", "output_name": "x"}}
    page.evaluate("async s => { await window.__jc.applySpec(s); }", spec)
    seek(page, 0)
    server = server_rgb(live_server, spec, 0)
    browser = browser_rgb(page)
    assert browser.shape == server.shape
    assert int(np.abs(browser - server).max()) <= tolerance


def _layers_spec(layer2: dict, master: list, side: int = 720) -> dict:
    return {"name": "parity_layers",
            "layers": [{"id": "layer_1", "name": "V1"}, {"id": "layer_2", "name": "V2", **layer2}],
            "clips": [
                {"id": "clip_1", "layer": "layer_1", "offset_sec": 0, "input": {"kind": "procedural", "width": 1280, "height": 720, "duration_sec": 4, "test_pattern": "colorbars"},
                 "passes": [{"id": "a", "shader_name": "edge_neon.slang"}]},
                # квадрат вписывается в кадр 16:9 с чёрными полями (сторона 720 — без передискретизации, поэтому сравнение точное)
                {"id": "clip_2", "layer": "layer_2", "offset_sec": 1, "input": {"kind": "procedural", "width": side, "height": side, "duration_sec": 2, "test_pattern": "checker"},
                 "passes": [{"id": "b", "shader_name": "crt_retro.slang"}]},
            ],
            "passes": master, "export": {"format": "png", "output_name": "x"}}


@pytest.mark.parametrize(
    "layer2,master,tolerance",
    [
        ({}, [], 3),                                                                        # непрозрачный слой поверх
        ({"opacity": 0.5}, [], 4),                                                          # половинная непрозрачность
        ({"opacity": 0.7, "blend": "screen"}, [], 4),                                       # режим «Экран»
        ({"blend": "add", "opacity": 0.6}, [{"id": "m", "shader_name": "crt_retro.slang"}], 4),   # «Сложение» + общий шейдер на композит
        ({"blend": "multiply"}, [{"id": "m", "shader_name": "edge_neon.slang"}], 12),       # «Умножение» + общий детектор краёв
    ],
    ids=["normal", "opacity50", "screen", "add+master_crt", "multiply+master_edge"],
)
def test_layered_composition_matches_server_render(page, live_server, layer2, master, tolerance):
    """Слои, непрозрачность, режимы наложения, вписывание клипа другой формы и общая цепочка: браузер = сервер."""
    open_studio(page, live_server)
    spec = _layers_spec(layer2, master)
    page.evaluate("async s => { await window.__jc.applySpec(s); }", spec)
    for t in (1.5, 0.5, 3.5):          # оба слоя / только нижний / второй клип уже закончился
        seek(page, t)
        server = server_rgb(live_server, spec, t)
        browser = browser_rgb(page)
        assert browser.shape == server.shape
        diff = np.abs(browser - server)
        limit = tolerance if t == 1.5 else min(tolerance, 4)       # без наложения расхождение меньше, но детектор краёв усиливает мелочи
        assert int(diff.max()) <= limit, f"t={t}: максимальное расхождение {int(diff.max())} > {limit}"


# ================================================================================================ hot reload ====
def test_hot_reload_pushes_shader_edits_to_open_page(page, live_server, root):
    open_studio(page, live_server)
    sh = root / "shaders" / "film_grade.slang"
    original = sh.read_text(encoding="utf-8")
    try:
        page.evaluate("() => { window.__marker = 'alive'; }")
        sh.write_text(original.replace("default=1.15", "default=1.7"), encoding="utf-8")
        page.wait_for_function("() => [...document.querySelectorAll('.toast')].some(t => t.innerText.includes('обновлён'))", timeout=30000)
        assert page.evaluate("() => window.__marker") == "alive"                # страница не перезагружалась
        sh.write_text(original.replace("return", "retur n", 1), encoding="utf-8")
        page.wait_for_function("() => document.querySelector('.pass .dot').classList.contains('err')", timeout=30000)
        assert "строка" in page.inner_text("#banners")
        assert pixel_stats(page)[2] > 0.5                                       # превью не пропало
        sh.write_text(original, encoding="utf-8")
        page.wait_for_function("() => document.querySelector('.pass .dot').classList.contains('ok')", timeout=30000)
    finally:
        sh.write_text(original, encoding="utf-8")


# ============================================================================================== таймлайн ====
def test_split_gives_independent_chains_and_undo_redo(page, live_server):
    open_studio(page, live_server)
    page.evaluate("() => window.__jc.player.seek(2.0)")
    page.keyboard.press("KeyS")
    a, b = clips(page)
    assert (a["offset"], a["dur"]) == (0, 2) and (b["offset"], b["start"], b["dur"]) == (2, 2, 3)
    assert a["passes"] == b["passes"] == ["film_grade.slang"]
    assert page.evaluate("() => [...window.__jc.state.selection]") == [b["id"]], "после разреза выделена правая половинка"
    ids = page.evaluate("() => window.__jc.state.project.clips.flatMap(c => c.passes.map(p => p.id))")
    assert len(ids) == len(set(ids)), "у копий цепочки разные идентификаторы проходов"

    # цепочки независимы: шейдер добавляется только выделенной (правой) половинке
    page.evaluate("async () => { await window.__jc.addPass('pixelate.slang'); }")
    a, b = clips(page)
    assert a["passes"] == ["film_grade.slang"] and "pixelate.slang" in b["passes"]

    page.keyboard.press("Control+KeyZ")                       # убрать pixelate
    assert clips(page)[1]["passes"] == ["film_grade.slang"]
    page.keyboard.press("Control+KeyZ")                       # убрать разрез
    assert len(clips(page)) == 1
    page.keyboard.press("Control+Shift+KeyZ")                 # вернуть разрез
    assert len(clips(page)) == 2
    page.keyboard.press("Control+KeyY")                       # вернуть pixelate
    assert "pixelate.slang" in clips(page)[1]["passes"]
    assert page.errors == []


def test_split_near_the_clip_edge_does_nothing_and_says_so(page, live_server):
    open_studio(page, live_server)
    page.evaluate("() => window.__jc.player.seek(0.01)")
    page.keyboard.press("KeyS")
    assert len(clips(page)) == 1
    page.wait_for_function("() => [...document.querySelectorAll('.toast')].some(t => t.innerText.includes('нечего резать'))", timeout=5000)


def test_mouse_gestures_reorder_trim_and_scrub(page, live_server):
    open_studio(page, live_server)
    page.evaluate("async () => { await window.__jc.actions.addTestcard(); await window.__jc.actions.addTestcard(); }")
    fit_timeline(page)                                          # всё помещается в окно: иначе жест промахнётся мимо клипа
    pps = page.evaluate("() => window.__jc.timeline.pps")
    order = lambda: [c["id"] for c in sorted(clips(page), key=lambda c: c["offset"])]
    assert order() == ["clip_1", "clip_2", "clip_3"]

    # 1) третий клип — в самое начало слоя: остальные сдвигаются
    b1, b3 = (page.locator(f'.tl-clip[data-id="{i}"]').bounding_box() for i in ("clip_1", "clip_3"))
    y = b3["y"] + b3["height"] / 2
    drag(page, b3["x"] + b3["width"] / 2, y, b1["x"] + 8, y)
    assert order() == ["clip_3", "clip_1", "clip_2"]
    assert [c["offset"] for c in sorted(clips(page), key=lambda c: c["offset"])] == [0, 5, 10]

    # 2) правая ручка первого клипа: потянуть на секунду влево
    h = page.locator('.tl-clip[data-id="clip_3"] .tl-handle.r').bounding_box()
    drag(page, h["x"] + 4.5, h["y"] + h["height"] / 2, h["x"] + 4.5 - pps, h["y"] + h["height"] / 2, steps=8)
    assert 3.5 < next(c for c in clips(page) if c["id"] == "clip_3")["dur"] < 4.3

    # 3) левая ручка второго: потянуть на полсекунды вправо (сдвигает начало и точку входа источника)
    h = page.locator('.tl-clip[data-id="clip_1"] .tl-handle.l').bounding_box()
    before = next(c for c in clips(page) if c["id"] == "clip_1")
    drag(page, h["x"] + 4.5, h["y"] + h["height"] / 2, h["x"] + 4.5 + pps * 0.5, h["y"] + h["height"] / 2, steps=6)
    after = next(c for c in clips(page) if c["id"] == "clip_1")
    shift = after["offset"] - before["offset"]
    assert 0.3 < shift < 1.0 and after["start"] == pytest.approx(before["start"] + shift, abs=1e-3)
    assert after["dur"] == pytest.approx(before["dur"] - shift, abs=1e-3)

    # 4) щелчок по линейке — перемотка
    r = page.locator(".tl-ruler").bounding_box()
    page.mouse.click(r["x"] + 3.0 * pps, r["y"] + r["height"] / 2)
    assert page.evaluate("() => window.__jc.player.time") == pytest.approx(3.0, abs=0.1)
    assert page.evaluate("() => window.__jc.timeline.gesture") is None
    assert page.errors == []


def test_clip_card_edits_timing_and_name(page, live_server):
    open_studio(page, live_server)
    num = lambda key: page.locator(f'#clipBody input[type=number][data-key="{key}"]')
    num("dur").fill("3")
    num("dur").press("Tab")
    assert clips(page)[0]["dur"] == 3 and page.evaluate("() => window.__jc.player.duration") == 3
    num("offset").fill("1.5")
    num("offset").press("Tab")
    assert clips(page)[0]["offset"] == 1.5 and page.evaluate("() => window.__jc.player.duration") == 4.5
    name = page.locator("#clipBody input[type=text]")
    name.fill("Заставка")
    name.press("Tab")
    assert clips(page)[0]["name"] == "Заставка"
    assert "Заставка" in page.locator(".tl-clip .tl-label .n").inner_text()
    page.locator("#clipBody input[type=checkbox]").uncheck()                  # выключенный клип не попадает в результат
    assert clips(page)[0]["enabled"] is False and page.evaluate("() => window.__jc.player.duration") == 0
    assert page.errors == []


def test_layer_header_controls_popup_rename_and_order(page, live_server):
    open_studio(page, live_server)
    layers = lambda: page.evaluate(LAYERS)
    page.click("#btnAddLayer")
    assert [l["id"] for l in layers()] == ["layer_1", "layer_2"]
    assert page.evaluate("() => window.__jc.state.activeLayer") == "layer_2"
    head = page.locator('.tl-head[data-layer="layer_2"]')
    for act, key in (("vis", "visible"), ("mute", "muted"), ("lock", "locked")):
        initial = layers()[1][key]
        head.locator(f'button[data-act="{act}"]').click()
        assert layers()[1][key] is (not initial), act
        head.locator(f'button[data-act="{act}"]').click()
        assert layers()[1][key] is initial, act

    head.locator('button[data-act="cfg"]').click()                              # окошко: непрозрачность, режим, удаление
    assert page.locator(".tl-pop").count() == 1
    page.locator(".tl-pop input[type=range]").fill("40")
    page.locator(".tl-pop select").select_option("multiply")
    page.mouse.click(700, 60)                                                   # щелчок снаружи закрывает окошко
    page.wait_for_timeout(250)
    assert page.locator(".tl-pop").count() == 0
    assert (layers()[1]["opacity"], layers()[1]["blend"]) == (0.4, "multiply")
    assert "40%" in head.inner_text()

    head.locator(".tl-lname").dblclick()                                        # переименование двойным щелчком
    page.keyboard.press("Control+A")
    page.keyboard.type("Титры")
    page.keyboard.press("Enter")
    assert layers()[1]["name"] == "Титры"

    page.locator('.tl-head[data-layer="layer_1"] button[data-act="up"]').click()  # V1 поверх остальных
    assert [l["id"] for l in layers()] == ["layer_2", "layer_1"]

    head.locator('button[data-act="cfg"]').click()                              # пустой слой удаляется
    page.locator(".tl-pop button.danger").click()
    page.wait_for_timeout(250)
    assert [l["id"] for l in layers()] == ["layer_1"]
    assert page.errors == []


@pytest.mark.ffmpeg
def test_library_plus_button_and_drag_to_lane(page, live_server, media):
    open_studio(page, live_server)
    add_file(page, media["video"], "video/mp4")
    page.locator("#mediaList .media-item", has_text="clip.mp4").first.locator("button").click()
    page.wait_for_function("() => window.__jc.state.project.clips.length === 2", timeout=30000)
    a, b = clips(page)
    assert b["layer"] == a["layer"] and b["offset"] == pytest.approx(a["dur"], abs=1e-3), "«+» кладёт клип в конец активного слоя"

    page.click("#btnAddLayer")
    where = page.evaluate("""() => { const lane = document.querySelector('.tl-lane[data-layer="layer_2"]'); const r = lane.getBoundingClientRect();
        return {x: r.left + 1.0 * window.__jc.timeline.pps + 1, y: r.top + r.height / 2}; }""")
    page.evaluate("""({x, y}) => { const item = document.querySelector('#mediaList .media-item'); const dt = new DataTransfer();
        item.dispatchEvent(new DragEvent('dragstart', {dataTransfer: dt, bubbles: true}));
        const lane = document.querySelector('.tl-lane[data-layer="layer_2"]');
        for (const t of ['dragenter', 'dragover', 'drop']) lane.dispatchEvent(new DragEvent(t, {dataTransfer: dt, clientX: x, clientY: y, bubbles: true, cancelable: true})); }""", where)
    page.wait_for_function("() => window.__jc.state.project.clips.length === 3", timeout=30000)
    dropped = clips(page)[2]
    assert dropped["layer"] == "layer_2" and dropped["offset"] == pytest.approx(1.0, abs=0.15)
    assert page.errors == []


def test_hotkeys_transport_views_zoom_and_selection(page, live_server):
    open_studio(page, live_server)
    page.evaluate("async () => { await window.__jc.actions.addTestcard(); }")
    fit_timeline(page)
    page.locator("body").click(position={"x": 700, "y": 60})                   # фокус — не в поле ввода
    time = lambda: page.evaluate("() => window.__jc.player.time")
    state = lambda key: page.evaluate(f"() => window.__jc.{key}")

    page.keyboard.press("Space")
    page.wait_for_timeout(500)
    assert state("player.playing") is True and time() > 0.1
    page.keyboard.press("Space")
    assert state("player.playing") is False
    page.keyboard.press("Home")
    assert time() == 0
    page.keyboard.press("ArrowRight")
    assert time() == pytest.approx(1 / 30, abs=1e-3)
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowLeft")
    assert time() == pytest.approx(1 / 30, abs=1e-3)
    page.keyboard.press("Shift+ArrowRight")
    assert time() == pytest.approx(1 + 1 / 30, abs=1e-3)
    page.keyboard.press("End")
    assert time() == pytest.approx(10 - 1 / 30, abs=1e-3), "«в конец» — последний кадр, а не пустота за ним"

    page.keyboard.press("KeyM")
    page.keyboard.press("KeyL")
    assert state("player.muted") is True and state("player.loop") is True
    for i, mode in enumerate(VIEW_MODES, 1):
        page.keyboard.press(f"Digit{i}")
        assert state("state.view") == mode

    pps = state("timeline.pps")
    page.keyboard.press("Equal")
    assert state("timeline.pps") == pytest.approx(pps * 1.25, rel=0.02)
    page.keyboard.press("Minus")
    assert state("timeline.pps") == pytest.approx(pps, rel=0.02)

    page.keyboard.press("Control+KeyA")
    assert sorted(page.evaluate("() => [...window.__jc.state.selection]")) == ["clip_1", "clip_2"]
    page.keyboard.press("Control+KeyD")
    assert len(clips(page)) == 4
    page.keyboard.press("Delete")                                               # удаляются выделенные копии
    assert [c["id"] for c in clips(page)] == ["clip_1", "clip_2"]
    page.keyboard.press("Control+KeyZ")
    assert len(clips(page)) == 4

    # в поле ввода горячие клавиши молчат: «kms » — это буквы, а не «m», «s» и т. п.
    muted, count = state("player.muted"), len(clips(page))
    page.fill("#outName", "")
    page.click("#outName")
    page.keyboard.type("kms ")
    assert page.input_value("#outName") == "kms " and state("player.muted") == muted and len(clips(page)) == count

    # русская раскладка: код клавиши тот же (KeyS), символ другой — разрез всё равно срабатывает
    page.locator("body").click(position={"x": 700, "y": 60})
    page.evaluate("() => { window.__jc.actions.selectClips(['clip_1']); window.__jc.player.seek(2.5); }")
    page.evaluate("() => window.dispatchEvent(new KeyboardEvent('keydown', {code: 'KeyS', key: 'ы', bubbles: true}))")
    assert len(clips(page)) == count + 1
    assert page.errors == []


@pytest.mark.ffmpeg
def test_playback_seeks_across_video_clips_stops_at_the_end_and_loops(page, live_server, media, extra_videos):
    open_studio(page, live_server)
    add_file(page, media["video"], "video/mp4")                   # 0 … 2 с
    add_file(page, extra_videos["mandel"], "video/mp4")           # 2 … 3 с
    page.evaluate("() => { for (const c of window.__jc.state.project.clips) c.passes = []; window.__jc.player.refresh(); }")
    assert page.evaluate("() => window.__jc.player.duration") == pytest.approx(3.0, abs=0.05)

    seen = []
    for t in (0.3, 1.5, 2.3, 2.8):                                # внутри первого ролика, на его конце и во втором ролике
        seek(page, t)
        seen.append(frame_changed(page, seen[-1] if seen else None))
    assert len(set(seen)) == len(seen), "кадры в разных точках должны отличаться"

    seek(page, 1.0)
    page.keyboard.press("Space")
    page.wait_for_timeout(700)
    t = page.evaluate("() => window.__jc.player.time")
    assert 1.4 < t < 2.4 and page.evaluate("() => window.__jc.player.playing") is True
    page.wait_for_function("() => !window.__jc.player.playing", timeout=15000)            # дошло до конца и остановилось
    assert page.evaluate("() => window.__jc.player.time") == pytest.approx(3.0, abs=0.05)

    page.keyboard.press("KeyL")                                                           # с зацикливанием
    page.evaluate("() => window.__jc.player.seek(2.5)")
    page.keyboard.press("Space")
    page.wait_for_timeout(1600)
    assert page.evaluate("() => window.__jc.player.playing") is True and page.evaluate("() => window.__jc.player.time") < 2.5
    page.keyboard.press("Space")
    assert page.errors == []


@pytest.mark.ffmpeg
def test_portrait_clip_resizes_the_canvas(page, live_server, extra_videos):
    open_studio(page, live_server)
    assert page.evaluate("() => window.__jc.previewer.size") == {"w": 1280, "h": 720}
    add_file(page, extra_videos["portrait"], "video/mp4")
    page.wait_for_function("() => window.__jc.previewer.size.w === 180 && window.__jc.previewer.size.h === 320", timeout=30000)
    page.wait_for_timeout(500)
    box = page.evaluate("""() => { const c = document.getElementById('glCanvas'), v = document.getElementById('viewport'), r = c.getBoundingClientRect();
        return {w: r.width, h: r.height, vw: v.clientWidth, vh: v.clientHeight, pw: c.width, ph: c.height}; }""")
    assert (box["pw"], box["ph"]) == (180, 320), "холст — размер опорного клипа"
    assert box["w"] / box["h"] == pytest.approx(180 / 320, abs=0.02), "на экране сохранены пропорции"
    assert box["w"] <= box["vw"] + 1 and box["h"] <= box["vh"] + 1, "и холст вписан в окно просмотра (это делает колбэк onResize плеера)"
    assert pixel_stats(page)[2] > 0.3
    assert page.errors == []


def test_timeline_resizer_zoom_and_snap_controls(page, live_server):
    open_studio(page, live_server)
    fit_timeline(page)
    h0 = page.evaluate("() => window.__jc.state.tl.height")
    r = page.locator("#tlResizer").bounding_box()
    drag(page, r["x"] + 100, r["y"] + 3, r["x"] + 100, r["y"] - 100, steps=8)
    h1 = page.evaluate("() => window.__jc.state.tl.height")
    assert h1 > h0 + 60, "ручка поднимает границу и увеличивает таймлайн"

    pps = page.evaluate("() => window.__jc.timeline.pps")
    page.click("#btnZoomIn")
    assert page.evaluate("() => window.__jc.timeline.pps") == pytest.approx(pps * 1.4, rel=0.02)
    page.click("#btnZoomOut")
    assert page.evaluate("() => window.__jc.timeline.pps") == pytest.approx(pps, rel=0.02)
    page.locator("#tlZoom").fill("100")
    assert page.evaluate("() => window.__jc.timeline.pps") == pytest.approx(400, rel=0.02)
    fit_timeline(page)
    assert page.evaluate("() => window.__jc.timeline.pps") == pytest.approx(pps, rel=0.02)
    assert page.evaluate("() => document.getElementById('tlZoom').value") != "100", "ползунок следует за масштабом"

    on = page.evaluate("() => window.__jc.timeline.snap")
    page.click("#btnSnapTl")
    assert page.evaluate("() => window.__jc.timeline.snap") is (not on)
    assert page.locator("#btnSnapTl.on").count() == (0 if on else 1)
    assert page.errors == []


# ================================================================================================= сессия ====
@pytest.mark.ffmpeg
def test_session_survives_reload(page, live_server, media):
    open_studio(page, live_server)
    add_file(page, media["video"], "video/mp4")
    add_file(page, media["png"], "image/png")
    page.click("#btnAddLayer")
    page.evaluate("""async () => { const J = window.__jc, p = J.state.project;
        p.layers[1].opacity = 0.6; p.layers[1].blend = 'screen';
        J.actions.selectClips([p.clips[1].id]);
        await J.addPass('pixelate.slang');
        const ps = J.state.project.clips[1].passes[0]; ps.params[Object.keys(ps.params)[0]] = 9; }""")
    page.click("#scopeSeg button[data-scope=master]")
    page.evaluate("async () => { await window.__jc.addPass('crt_retro.slang'); }")
    page.click("#scopeSeg button[data-scope=clip]")
    page.click("button.fmt-chip:has-text('GIF')")
    page.fill("#outName", "my_session")
    page.keyboard.press("Tab")
    page.click("#viewSeg button[data-mode=split]")
    page.locator("body").click(position={"x": 700, "y": 60})
    page.keyboard.press("KeyM")
    page.keyboard.press("KeyL")
    page.evaluate("() => window.__jc.timeline.setZoom(150)")
    page.wait_for_timeout(900)                                                  # сохранение отложено на 400 мс

    snapshot = """() => { const J = window.__jc, s = J.state, p = s.project; return {
        clips: p.clips.map(c => ({id: c.id, layer: c.layer, off: +c.offset.toFixed(3), start: +c.start.toFixed(3), dur: +c.dur.toFixed(3),
                                  media: p.media[c.media].kind + ':' + p.media[c.media].name, passes: c.passes.map(x => [x.shader, x.params])})),
        layers: p.layers.map(l => [l.id, l.name, l.opacity, l.blend, l.visible]), master: p.masterPasses.map(x => x.shader),
        selection: [...s.selection], activeLayer: s.activeLayer, name: s.exp.name, fmt: s.exp.format, picked: s.exp.userPickedFormat,
        view: s.view, scope: s.scope, pps: Math.round(s.tl.pps), snap: s.tl.snap, muted: J.player.muted, loop: J.player.loop }; }"""
    before = page.evaluate(snapshot)
    page.reload()
    page.wait_for_function("window.__jc && window.__jc.state.ready", timeout=60000)
    page.wait_for_timeout(800)
    after = page.evaluate(snapshot)
    assert after == before
    assert before["fmt"] == "gif" and before["muted"] and before["loop"] and before["view"] == "split"
    assert page.evaluate("() => window.__jc.previewer.size") == {"w": 320, "h": 180}
    assert pixel_stats(page)[2] > 0.3, "после восстановления предпросмотр жив"
    assert page.evaluate("() => document.getElementById('tlZoom').value") != "40", "ползунок масштаба показывает сохранённый масштаб"
    assert page.errors == []


@pytest.mark.ffmpeg
def test_session_drops_vanished_files_and_unknown_shaders(page, live_server):
    session = {
        "v": 2,
        "project": {
            "media": {
                "media_1": {"id": "media_1", "kind": "testcard", "variant": "colorbars", "name": "Тест-карта", "width": 1280, "height": 720, "info": {"width": 1280, "height": 720, "fps": 30}},
                "media_2": {"id": "media_2", "kind": "image", "path": "/nonexistent/lost.png", "name": "lost.png", "info": {"width": 100, "height": 100}},
            },
            "layers": [{"id": "layer_1", "name": "V1"}],
            "clips": [
                {"id": "clip_1", "layer": "layer_1", "name": "Карта", "media": "media_1", "offset": 0, "start": 0, "dur": 3, "passes": [
                    {"id": "pass_1", "shader": "film_grade.slang", "enabled": True, "params": {"u_grain": 0.33, "u_obsolete": 5}},
                    {"id": "pass_2", "shader": "ghost_shader.slang", "enabled": True, "params": {}}]},
                {"id": "clip_2", "layer": "layer_1", "name": "Потерянный", "media": "media_2", "offset": 3, "start": 0, "dur": 2, "passes": []},
            ],
            "masterPasses": [],
        },
        "selection": ["clip_1"],
    }
    page.add_init_script(f"localStorage.setItem('jclarity.studio', {json.dumps(json.dumps(session))});")
    open_studio(page, live_server)
    c = clips(page)
    assert [x["id"] for x in c] == ["clip_1"], "клип с пропавшим файлом убран"
    assert c[0]["passes"] == ["film_grade.slang"], "шейдера, которого нет на диске, в проекте уже нет"
    params = page.evaluate("() => window.__jc.state.project.clips[0].passes[0].params")
    assert params["u_grain"] == 0.33 and "u_obsolete" not in params, "значения параметров сохранены, устаревшие отброшены"
    assert page.evaluate("() => window.__jc.state.restored") is True
    messages = " ".join(toasts(page))
    assert "Файлы не найдены" in messages and "lost.png" in messages and "Шейдеры не найдены" in messages and "ghost_shader.slang" in messages
    assert pixel_stats(page)[2] > 0.3
    assert [e for e in page.errors if "400" not in e and "404" not in e] == []   # ответ сервера на пропавший файл — ожидаемый


def test_old_single_chain_session_is_migrated(page, live_server):
    """Сессия прежней версии студии (один источник, одна цепочка) не теряет шейдеры: они уходят в цепочку клипа-тест-карты."""
    old = {"passes": [{"shader": "crt_retro.slang", "enabled": True, "params": {}, "collapsed": True}, {"shader": "vignette_does_not_exist.slang", "params": {}}]}
    page.add_init_script(f"localStorage.setItem('jclarity.studio', {json.dumps(json.dumps(old))});")
    open_studio(page, live_server)
    c = clips(page)
    assert len(c) == 1 and c[0]["kind"] == "testcard" and c[0]["passes"] == ["crt_retro.slang"]
    assert page.evaluate("() => window.__jc.state.project.clips[0].passes[0].collapsed") is True
    assert page.errors == []


# ================================================================================================ экспорт ====
@pytest.mark.ffmpeg
def test_export_frame_joined_and_each_clip_from_the_ui(page, live_server, media, root):
    open_studio(page, live_server)
    add_file(page, media["video"], "video/mp4")                                  # 0 … 2 с со звуком
    add_file(page, media["png"], "image/png")                                    # фото 320×180, укорачиваем до секунды
    dur = page.locator('#clipBody input[type=number][data-key="dur"]')
    dur.fill("1")
    dur.press("Tab")
    assert page.evaluate("() => window.__jc.player.duration") == pytest.approx(3.0, abs=0.05)
    out = root / "workspace" / "outputs"
    probe_out = lambda job, i=0: Path(job["result"]["files"][i])

    # 1) кадр под плейхедом (на фото)
    seek(page, 2.4)
    page.click("button.fmt-chip:has-text('PNG')")
    assert "кадр 0:02.40" in page.inner_text("#outSummary")
    page.fill("#outName", "ui_frame")
    job = run_job(page)
    assert job["status"] == "done", job
    assert Image.open(probe_out(job)).size == (320, 180)

    # 2) весь таймлайн одним роликом: длительность = сумма клипов, звук сохранён
    page.click("button.fmt-chip:has-text('MP4 · H.264')")
    page.fill("#outName", "ui_joined")
    job = run_job(page)
    assert job["status"] == "done", job
    info = ffprobe_json(probe_out(job))
    kinds = {s["codec_type"] for s in info["streams"]}
    assert float(info["format"]["duration"]) == pytest.approx(3.0, abs=0.2) and kinds == {"video", "audio"}
    video = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert (video["width"], video["height"]) == (320, 180)

    # 3) каждый клип — отдельным файлом
    page.click("#exportScope >> text=Каждый клип")
    assert "файлов: 2" in page.inner_text("#outSummary")
    page.fill("#outName", "ui_each")
    job = run_job(page)
    assert job["status"] == "done" and len(job["result"]["files"]) == 2, job
    names = sorted(Path(f).name for f in job["result"]["files"])
    assert names[0].startswith("ui_each_01_") and names[1].startswith("ui_each_02_")
    durations = [float(ffprobe_json(Path(f))["format"]["duration"]) for f in sorted(job["result"]["files"])]
    assert durations[0] == pytest.approx(2.0, abs=0.2) and durations[1] == pytest.approx(1.0, abs=0.2)
    assert job["message"] == "Готово: 2 файла"
    assert all((out / n).exists() for n in names)
    page.wait_for_function("() => document.querySelectorAll('#results .res-thumb').length >= 4", timeout=15000)    # кадр + ролик + два файла «каждый клип»
    assert page.errors == []


# ===================================================================================== пресеты и JSON ====
def test_presets_roundtrip_spec_json_and_url_param(browser, page, live_server):
    open_studio(page, live_server)
    # параметр шейдера — ползунком; цепочка выбранного клипа сохраняется как пресет (даже с новым, ещё «ненайденным» именем)
    slider = page.locator(".pass").first.locator("input[type=range]").first
    before = page.evaluate("() => JSON.stringify(window.__jc.state.project.clips[0].passes[0].params)")
    slider.fill(slider.get_attribute("max"))
    tuned = page.evaluate("() => window.__jc.state.project.clips[0].passes[0].params")
    assert json.dumps(tuned) != before
    page.fill("#presetInput", "ui_look")
    page.click("#btnPresetSave")                                                 # подсказка «не найден» не должна перехватывать клик
    page.wait_for_function("() => [...document.querySelectorAll('.toast')].some(t => t.innerText.includes('Пайплайн сохранён'))", timeout=15000)
    saved = json.load(urllib.request.urlopen(f"{live_server}/api/pipelines/ui_look"))
    assert [p["shader_name"] for p in saved["passes"]] == ["film_grade.slang"] and saved["passes"][0]["params"] == tuned
    assert saved["input"]["kind"] == "procedural" and not saved["clips"], "пресет — цепочка шейдеров, а не весь проект"

    # новый клип без шейдеров: загрузка пресета кладёт цепочку только в него
    page.evaluate("async () => { await window.__jc.actions.addTestcard(); }")
    assert clips(page)[1]["passes"] == []
    page.fill("#presetInput", "ui_look")
    page.click("#btnPresetLoad")
    page.wait_for_function("() => window.__jc.state.project.clips[1].passes.length === 1", timeout=15000)
    assert page.evaluate("() => window.__jc.state.project.clips[1].passes[0].params") == tuned
    assert clips(page)[0]["passes"] == ["film_grade.slang"]

    # JSON-спецификация: показывает весь проект, и правка применяется
    page.click("#cardJson .card-h")
    spec = json.loads(page.input_value("#specJson"))
    assert len(spec["clips"]) == 2 and len(spec["layers"]) == 1 and spec["export"]["format"]
    spec["clips"][0]["passes"] = []
    page.fill("#specJson", json.dumps(spec))
    page.click("#btnSpecApply")
    page.wait_for_function("() => window.__jc.state.project.clips[0].passes.length === 0", timeout=15000)
    assert clips(page)[1]["passes"] == ["film_grade.slang"]

    # удаление пресета
    page.fill("#presetInput", "ui_look")
    page.click("#btnPresetDelete")
    page.wait_for_function("""async () => { const r = await fetch('/api/pipelines/ui_look'); return r.status === 404; }""", timeout=15000)

    # ?add=<шейдер> (ссылка «Открыть в студии» из песочницы) добавляет шейдер и чистит адрес
    fresh = browser.new_page(viewport={"width": 1500, "height": 850})
    fresh.set_default_timeout(60000)
    try:
        open_studio(fresh, live_server, "/?add=duotone.glsl")
        assert fresh.evaluate("() => window.__jc.state.project.clips.map(c => c.passes.map(p => p.shader))") == [["duotone.glsl"]]
        assert fresh.url.rstrip("/") == live_server
    finally:
        fresh.close()
    assert [e for e in page.errors if "404" not in e] == []                     # 404 — наша же проверка, что пресет удалён


@pytest.mark.ffmpeg
def test_json_files_dropped_on_the_window(page, live_server, tmp_path):
    """Классический .json-пайплайн ложится цепочкой на выбранный клип; таймлайновый заменяет проект целиком."""
    open_studio(page, live_server)
    classic = tmp_path / "classic_look.json"
    classic.write_text(json.dumps({"name": "classic_look", "input": {"kind": "procedural"}, "passes": [{"id": "a", "shader_name": "crt_retro.slang"}, {"id": "b", "shader_name": "vhs_glitch.slang"}],
                                   "export": {"format": "gif", "output_name": "classic_out"}}), encoding="utf-8")
    drop(page, classic, "application/json")
    page.wait_for_function("() => window.__jc.state.project.clips[0].passes.length === 2", timeout=30000)
    assert clips(page)[0]["passes"] == ["crt_retro.slang", "vhs_glitch.slang"] and len(clips(page)) == 1
    assert page.evaluate("() => window.__jc.state.exp.format") == "gif"

    timeline = tmp_path / "timeline_project.json"
    timeline.write_text(json.dumps({"name": "tl", "layers": [{"id": "layer_1", "name": "V1"}], "clips": [
        {"id": "c1", "layer": "layer_1", "name": "A", "offset_sec": 0, "input": {"kind": "procedural", "width": 640, "height": 360, "duration_sec": 2, "test_pattern": "gradient"}, "passes": []}],
        "export": {"format": "mp4", "output_name": "from_json"}}), encoding="utf-8")
    drop(page, timeline, "application/json")                                     # confirm() «заменит текущий проект» принимается обработчиком диалогов
    page.wait_for_function("() => window.__jc.state.project.clips.length === 1 && window.__jc.state.project.clips[0].name === 'A'", timeout=30000)
    assert page.evaluate("() => window.__jc.state.exp.name") == "from_json" and page.evaluate("() => window.__jc.player.duration") == 2
    assert page.errors == []
