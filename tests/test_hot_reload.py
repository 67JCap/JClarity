"""Hot reload: наблюдатель файлов — правка, атомарная запись (tmp→rename), новая библиотека, CSS/JS, удаление."""

import os
import shutil
import time

import pytest

from jclarity.hot_reload import HotReloadManager, HotReloadWatcher

pytestmark = pytest.mark.slang


@pytest.fixture()
def rig(tmp_path, shaders_dir):
    sh, pl, st = tmp_path / "shaders", tmp_path / "pipelines", tmp_path / "static"
    (sh / "lib").mkdir(parents=True)
    pl.mkdir()
    st.mkdir()
    shutil.copy(shaders_dir / "passthrough.slang", sh / "passthrough.slang")
    mgr = HotReloadManager()
    events: list[dict] = []
    mgr.publish = lambda p: events.append({k: v for k, v in p.items() if k not in ("compile_result", "source")})  # type: ignore[method-assign]
    mgr.prime(sh)
    w = HotReloadWatcher(mgr, sh, pl, st)
    w.start()
    time.sleep(0.4)
    yield sh, pl, st, events
    w.stop()


def wait_for(events, pred, timeout=15.0):
    t = time.time()
    while time.time() - t < timeout:
        if any(pred(e) for e in events):
            return True
        time.sleep(0.1)
    return False


def test_in_place_edit_and_dedupe(rig):
    sh, _pl, _st, events = rig
    src = (sh / "passthrough.slang").read_text(encoding="utf-8")
    (sh / "passthrough.slang").write_text(src, encoding="utf-8")                  # тот же текст — события быть не должно
    time.sleep(1.0)
    assert not events
    (sh / "passthrough.slang").write_text(src + "\n// edit\n", encoding="utf-8")
    assert wait_for(events, lambda e: e["event"] == "shader_updated" and e["shader_name"] == "passthrough.slang" and e["success"])


def test_atomic_replace_like_editors_do(rig):
    sh, _pl, _st, events = rig
    src = (sh / "passthrough.slang").read_text(encoding="utf-8")
    tmp = sh / "passthrough.slang.tmp"
    tmp.write_text(src + "\n// via rename\n", encoding="utf-8")
    os.replace(tmp, sh / "passthrough.slang")
    assert wait_for(events, lambda e: e["event"] == "shader_updated" and e["shader_name"] == "passthrough.slang")


def test_create_and_delete(rig):
    sh, _pl, _st, events = rig
    (sh / "fresh.glsl").write_text("uniform sampler2D u_input_tex; in vec2 v_uv; out vec4 c; void main(){ c = texture(u_input_tex, v_uv); }\n", encoding="utf-8")
    assert wait_for(events, lambda e: e["event"] == "shader_updated" and e["shader_name"] == "fresh.glsl")
    (sh / "fresh.glsl").unlink()
    assert wait_for(events, lambda e: e["event"] == "shader_removed" and e["shader_name"] == "fresh.glsl")


def test_library_change_recompiles_dependents(rig):
    sh, _pl, _st, events = rig
    (sh / "lib" / "common.slang").write_text("float one() { return 1.0; }\n", encoding="utf-8")
    assert wait_for(events, lambda e: e["event"] == "library_updated")
    assert any(e["event"] == "shader_updated" and e.get("origin") == "library" for e in events)


def test_css_js_and_pipelines(rig):
    _sh, pl, st, events = rig
    (st / "app.css").write_text("body{}", encoding="utf-8")
    (st / "studio.js").write_text("//", encoding="utf-8")
    (pl / "p.json").write_text("{}", encoding="utf-8")
    assert wait_for(events, lambda e: e["event"] == "css_updated")
    assert wait_for(events, lambda e: e["event"] == "ui_updated")
    assert wait_for(events, lambda e: e["event"] == "pipeline_updated" and e["pipeline_name"] == "p")


def test_editor_temp_files_are_ignored(rig):
    sh, _pl, _st, events = rig
    (sh / ".passthrough.slang.swp").write_text("x", encoding="utf-8")
    (sh / "passthrough.slang~").write_text("x", encoding="utf-8")
    time.sleep(1.0)
    assert not events
