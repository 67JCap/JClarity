"""Статические проверки интерфейса: id в JS существуют в HTML, ссылки на файлы живые, вершинный шейдер совпадает с серверным."""

import re
from pathlib import Path

import pytest

from jclarity.compiler.glsl_adapter import WEBGL2_VERTEX

STATIC = Path(__file__).resolve().parent.parent / "jclarity" / "web" / "static"


def ids_in_html(html: str) -> set[str]:
    return set(re.findall(r'\bid="([^"]+)"', html))


@pytest.mark.parametrize("page,script", [("studio.html", "studio.js"), ("sandbox.html", "sandbox.js")])
def test_every_dom_id_used_by_script_exists_in_html(page, script):
    html = (STATIC / page).read_text(encoding="utf-8")
    js = (STATIC / "js" / script).read_text(encoding="utf-8")
    used = set(re.findall(r"\$id\('([A-Za-z0-9_-]+)'\)", js)) | set(re.findall(r"getElementById\('([A-Za-z0-9_-]+)'\)", js))
    dynamic = {"toasts"}                                      # создаётся скриптом при необходимости
    missing = sorted(i for i in used - ids_in_html(html) - dynamic)
    assert not missing, f"{script} обращается к несуществующим id: {missing}"


@pytest.mark.parametrize("page", ["studio.html", "sandbox.html"])
def test_html_references_existing_files(page):
    html = (STATIC / page).read_text(encoding="utf-8")
    for ref in re.findall(r'(?:href|src)="(/static/[^"]+)"', html):
        assert (STATIC / ref.removeprefix("/static/")).is_file(), ref


def test_js_modules_import_only_existing_files():
    for js in (STATIC / "js").rglob("*.js"):
        for rel in re.findall(r"from '(\.{1,2}/[^']+)'", js.read_text(encoding="utf-8")):
            assert (js.parent / rel).resolve().is_file(), f"{js.name} → {rel}"


def test_browser_vertex_shader_equals_server_vertex_shader():
    src = (STATIC / "js" / "lib" / "gl.js").read_text(encoding="utf-8")
    m = re.search(r"export const VERTEX_SRC = `(.*?)`;", src, re.S)
    assert m and m.group(1) == WEBGL2_VERTEX


def test_no_external_resources_so_the_ui_works_offline():
    for f in list(STATIC.glob("*.html")) + list(STATIC.rglob("*.css")) + list(STATIC.rglob("*.js")):
        text = f.read_text(encoding="utf-8")
        assert not re.search(r'(?:src|href)="https?://', text), f.name
        assert "cdn." not in text and "googleapis" not in text, f.name
