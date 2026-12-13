"""Итоговый GLSL линкуется РЕАЛЬНЫМ драйвером OpenGL 3.30 (ModernGL): регрессия «чёрного экрана» из версии 0.1."""

import pytest

from jclarity.compiler import DESKTOP_VERTEX, SlangCompiler

pytestmark = [pytest.mark.slang, pytest.mark.gpu]


def test_all_shaders_and_corpus_link_on_real_opengl(shaders_dir, fixtures):
    from jclarity.media.gpu_renderer import create_gl_context

    ctx = create_gl_context()
    comp = SlangCompiler(use_cache=False)
    try:
        files = sorted([*shaders_dir.glob("*.slang"), *shaders_dir.glob("*.glsl"), *(fixtures / "corpus").glob("*.*")])
        assert len(files) >= 20
        for f in files:
            r = comp.compile_file(f)
            assert r.success, f"{f.name}: {r.error_summary()}"
            prog = ctx.program(vertex_shader=DESKTOP_VERTEX, fragment_shader=r.desktop_source)   # бросит при ошибке GLSL
            prog.release()
    finally:
        ctx.release()
