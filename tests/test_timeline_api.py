"""REST и инструменты ИИ для таймлайна со слоями: задания с прогрессом по клипам, сводка, превью, нарезка, лента кадров."""

from __future__ import annotations

import io
import json
import time

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from tests.conftest import HAS_FFMPEG

pytestmark = [pytest.mark.slang, pytest.mark.gpu]


@pytest.fixture(scope="module")
def client():
    from jclarity.web.app import app

    with TestClient(app) as c:
        yield c


def wait_job(client, jid, timeout=90):
    t = time.time()
    while time.time() - t < timeout:
        j = client.get(f"/api/jobs/{jid}").json()
        if j["status"] in ("done", "error", "cancelled"):
            return j
        time.sleep(0.15)
    raise AssertionError("job timeout")


def proc(duration, pattern="colorbars", w=160, h=90):
    return {"kind": "procedural", "width": w, "height": h, "duration_sec": duration, "fps": 10, "test_pattern": pattern}


def spec(mode="joined", fmt="png_seq", name="api_tl"):
    return {
        "name": name,
        "layers": [{"id": "base", "name": "V1"}, {"id": "top", "name": "V2", "opacity": 0.5, "blend": "screen"}],
        "clips": [
            {"id": "a", "name": "Первый", "layer": "base", "offset_sec": 0, "input": proc(0.4)},
            {"id": "b", "name": "Второй", "layer": "base", "input": proc(0.4, "gradient"),
             "passes": [{"id": "bw", "shader_name": "black_and_white.slang"}]},
            {"id": "c", "name": "Верх", "layer": "top", "offset_sec": 0.2, "input": proc(0.3, "checker")},
        ],
        "export": {"format": fmt, "output_name": name, "fps": 10, "timeline_mode": mode, "overwrite": True},
    }


def test_validate_returns_the_resolved_timeline(client):
    v = client.post("/api/pipeline/validate", json=spec()).json()
    assert v["valid"], v["errors"]
    assert v["timeline"] is True and v["duration_sec"] == 0.8
    assert [(c["id"], c["layer"], c["offset_sec"]) for c in v["clips"]] == [("a", "base", 0.0), ("b", "base", 0.4), ("c", "top", 0.2)]


def test_timeline_endpoint_describes_layers_and_clips(client):
    d = client.post("/api/pipeline/timeline", json=spec()).json()
    assert [ly["id"] for ly in d["layers"]] == ["base", "top"]
    assert d["layers"][1]["blend"] == "screen" and d["layers"][0]["clips"] == ["a", "b"]
    assert d["total_frames"] == 8 and d["output"]["width"] == 160


def test_invalid_timeline_is_rejected_with_reasons(client):
    bad = spec()
    bad["clips"][1]["offset_sec"] = 0.2  # «b» начинается внутри «a» на том же слое
    r = client.post("/api/jobs", json=bad)
    assert r.status_code == 422 and any("пересекаются" in e for e in r.json()["detail"]["errors"])
    broken = spec()
    broken["clips"][2]["layer"] = "ghost"
    assert client.post("/api/pipeline/validate", json=broken).status_code == 422  # неизвестный слой — ошибка модели


def test_joined_job_reports_result_for_every_clip(client):
    r = client.post("/api/jobs", json=spec())
    assert r.status_code == 200, r.text
    j = wait_job(client, r.json()["id"])
    assert j["status"] == "done", j
    res = j["result"]
    assert res["frames_processed"] == 8 and len(res["files"]) == 1
    assert [(c["clip_id"], c["start_sec"]) for c in res["clips"]] == [("a", 0.0), ("b", 0.4), ("c", 0.2)]


def test_separate_job_exposes_clip_progress_and_all_files(client):
    r = client.post("/api/jobs", json=spec("separate", name="api_sep"))
    assert r.status_code == 200, r.text
    j = wait_job(client, r.json()["id"])
    assert j["status"] == "done", j
    assert j["clips_total"] == 3 and j["clip_index"] == 2 and j["clip_name"] == "Верх"
    assert len(j["result"]["files"]) == 3 and j["message"] == "Готово: 3 файла"
    names = {f.rsplit("/", 1)[-1] for f in j["result"]["files"]}
    assert names == {"api_sep_01_Первый.zip", "api_sep_02_Второй.zip", "api_sep_03_Верх.zip"}
    for f in j["result"]["files"]:
        assert client.get(f"/api/outputs/{f.rsplit('/', 1)[-1]}/download").status_code == 200


def test_preview_composites_and_survives_non_latin_warnings(client):
    r = client.post("/api/pipeline/preview?time_sec=0.3&max_dim=200", json=spec())
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    meta = json.loads(r.headers["X-JClarity-Meta"])
    assert meta["timeline"] is True and meta["clips"] == ["a", "c"]
    assert Image.open(io.BytesIO(r.content)).size == (160, 90)

    r = client.post("/api/pipeline/preview?time_sec=0.1&clip=b&compare=true", json=spec())
    assert r.status_code == 200 and json.loads(r.headers["X-JClarity-Meta"])["clips"] == ["b"]
    assert client.post("/api/pipeline/preview?clip=nope", json=spec()).status_code == 400


def test_saved_project_is_listed_with_its_clips(client):
    body = spec()
    assert client.put("/api/pipelines/api_project", json=body).status_code == 200
    item = next(p for p in client.get("/api/pipelines").json()["pipelines"] if p["name"] == "api_project")
    assert (item["project"], item["clips"], item["layers"], item["passes"]) == (True, 3, 2, 1)
    loaded = client.get("/api/pipelines/api_project").json()
    assert [c["id"] for c in loaded["clips"]] == ["a", "b", "c"] and loaded["layers"][1]["blend"] == "screen"
    client.delete("/api/pipelines/api_project")


# ---------------------------------------------------------------------------------------- ИИ --
def call(client, name, args):
    r = client.post(f"/api/ai/tools/{name}", json=args)
    assert r.status_code == 200, r.text
    return r.json()


def test_ai_inspect_and_split_clip(client):
    body = spec()
    d = call(client, "inspect_timeline", {"pipeline": body})
    assert d["duration_sec"] == 0.8 and len(d["clips"]) == 3

    out = call(client, "split_clip", {"pipeline": body, "at_sec": 0.25, "clip_id": "a"})
    assert out["cuts"] == [{"clip": "a", "new_clip": "a_2", "at_sec": 0.25, "layer": "base"}]
    clips = {c["id"]: c for c in out["pipeline"]["clips"]}
    assert clips["a"]["input"]["duration_sec"] == 0.25 and clips["a_2"]["input"]["duration_sec"] == 0.15
    assert clips["a_2"]["offset_sec"] == 0.25 and clips["a_2"]["layer"] == "base"
    # правка корректна: получившийся таймлайн той же длины и без пересечений
    again = call(client, "inspect_timeline", {"pipeline": out["pipeline"]})
    assert again["duration_sec"] == 0.8 and not again["errors"]


def test_ai_split_without_clip_id_cuts_every_clip_under_the_point(client):
    out = call(client, "split_clip", {"pipeline": spec(), "at_sec": 0.3})  # под 0.3 с лежат «a» и «c» (разные слои)
    assert {(c["clip"], c["new_clip"]) for c in out["cuts"]} == {("a", "a_2"), ("c", "c_2")}


def test_ai_split_refuses_points_outside_clips(client):
    r = client.post("/api/ai/tools/split_clip", json={"pipeline": spec(), "at_sec": 5.0})
    assert r.status_code == 400 and "нельзя разрезать" in r.json()["detail"]
    r = client.post("/api/ai/tools/split_clip", json={"pipeline": spec(), "at_sec": 0.01, "clip_id": "a"})
    assert r.status_code == 400 and "к краю" in r.json()["detail"]


def test_ai_split_turns_a_classic_pipeline_into_a_timeline(client):
    classic = {
        "name": "classic", "input": proc(1.0),
        "passes": [{"id": "p", "shader_name": "black_and_white.slang"}],
        "export": {"format": "png_seq", "output_name": "classic_split", "fps": 10},
    }
    out = call(client, "split_clip", {"pipeline": classic, "at_sec": 0.4})
    p = out["pipeline"]
    assert [c["id"] for c in p["clips"]] == ["clip_1", "clip_2"] and p["passes"] == []
    assert all(c["passes"][0]["shader_name"] == "black_and_white.slang" for c in p["clips"]), "цепочка клипа скопирована в обе половины"
    res = call(client, "run_pipeline", {"pipeline": p})
    assert res["started"] and res["status"] == "done" and res["result"]["frames_processed"] == 10


def test_ai_run_pipeline_with_timeline_reports_clip_progress(client):
    out = call(client, "run_pipeline", {"pipeline": spec("separate", name="ai_sep")})
    assert out["status"] == "done" and out["clips_total"] == 3 and len(out["result"]["files"]) == 3


def test_ai_render_preview_accepts_a_clip(client):
    out = call(client, "render_preview", {"pipeline": spec(), "time_sec": 0.1, "clip": "b", "compare": False})
    assert out["ok"] and out["clips"] == ["b"] and out["image_png_base64"]


# ------------------------------------------------------------------------------- лента кадров --
def test_filmstrip_of_an_image_is_one_tile(client, media):
    up = client.post("/api/media/upload", files={"file": ("card.png", media["png"].read_bytes(), "image/png")}).json()
    r = client.get("/api/media/filmstrip", params={"path": up["path"], "count": 10, "height": 54})
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert r.headers["X-Filmstrip-Count"] == "1"
    w = int(r.headers["X-Filmstrip-Tile-Width"])
    assert Image.open(io.BytesIO(r.content)).size == (w, 54)


@pytest.mark.ffmpeg
@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg не найден")
def test_filmstrip_of_a_video_has_one_tile_per_requested_frame_and_is_cached(client, media):
    up = client.post("/api/media/upload", files={"file": ("clip.mp4", media["video"].read_bytes(), "video/mp4")}).json()
    t0 = time.time()
    r = client.get("/api/media/filmstrip", params={"path": up["path"], "count": 8, "height": 48})
    first = time.time() - t0
    assert r.status_code == 200 and r.headers["X-Filmstrip-Count"] == "8"
    w = int(r.headers["X-Filmstrip-Tile-Width"])
    assert Image.open(io.BytesIO(r.content)).size == (8 * w, 48)
    t0 = time.time()
    again = client.get("/api/media/filmstrip", params={"path": up["path"], "count": 8, "height": 48})
    assert again.content == r.content and time.time() - t0 <= first + 0.5


def test_filmstrip_rejects_unknown_files(client):
    r = client.get("/api/media/filmstrip", params={"path": "definitely_missing.mp4"})
    assert r.status_code == 400 and "не найден" in r.json()["detail"]


def test_russian_plural_forms_for_file_counts():
    from jclarity.pipeline.jobs import _plural_ru

    forms = ("файл", "файла", "файлов")
    got = [_plural_ru(n, *forms) for n in (1, 2, 4, 5, 11, 12, 14, 21, 22, 25, 101, 111)]
    assert got == ["файл", "файла", "файла", "файлов", "файлов", "файлов", "файлов", "файл", "файла", "файлов", "файл", "файлов"]
