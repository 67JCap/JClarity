"""Модель таймлайна (js/lib/timeline_model.js) — чистая логика без DOM — проверяется под Node: разрезы, обрезка, перемещение,
слои, дубли, удаление со сдвигом, нормализация проекта, привязка. Тот же код работает в браузере."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
MODEL = ROOT / "jclarity" / "web" / "static" / "js" / "lib" / "timeline_model.js"
CHECK = Path(__file__).resolve().parent / "js" / "timeline_model.check.mjs"

NODE = shutil.which("node")


@pytest.mark.skipif(NODE is None, reason="Node.js не найден (нужен только для проверки чистой логики модели таймлайна)")
def test_timeline_model_logic(tmp_path):
    # Модель — ES-модуль с расширением .js: чтобы Node любой версии принял его без package.json, кладём копию как .mjs
    shutil.copy(MODEL, tmp_path / "timeline_model.mjs")
    shutil.copy(CHECK, tmp_path / "check.mjs")
    r = subprocess.run([NODE, str(tmp_path / "check.mjs")], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, f"{r.stdout}\n{r.stderr}"
    assert "all assertions passed" in r.stdout
