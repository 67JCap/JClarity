"""Серверный GPU-рендерер на ModernGL — тот же GLSL, что исполняется в браузере.

Соглашения (одинаковы с WebGL-превью, поэтому результат совпадает):

* ``v_uv`` — начало координат в **левом нижнем** углу кадра (как в OpenGL/Shadertoy);
* вход ``u_input_tex`` — результат предыдущего прохода (для первого — исходный кадр);
* ``u_source_tex`` — исходный кадр без обработки;
* текстуры RGBA8, фильтр LINEAR, CLAMP_TO_EDGE;
* кадры на входе/выходе — массивы ``(H, W, 4) uint8`` со строками **сверху вниз**
  (рендерер сам переворачивает их при загрузке/чтении, как это делает ``UNPACK_FLIP_Y_WEBGL`` в браузере).
"""

from __future__ import annotations

import os
import struct
import sys
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from jclarity.compiler.glsl_adapter import DESKTOP_VERTEX
from jclarity.compiler.models import GlUniform

try:  # ModernGL необязателен для импорта пакета (нужен только для рендера)
    import moderngl
except Exception:  # pragma: no cover
    moderngl = None  # type: ignore[assignment]


class GpuUnavailableError(RuntimeError):
    """Не удалось создать OpenGL-контекст для серверного рендера."""


FLATTEN_FRAG = """#version 330 core
uniform sampler2D u_tex;
uniform vec3 u_bg;
in vec2 v_uv;
out vec4 o_color;
void main() {
    vec4 c = texture(u_tex, v_uv);
    o_color = vec4(mix(u_bg, c.rgb, c.a), 1.0);
}
"""

BUILTIN_SAMPLER_UNITS = {"u_input_tex": 0, "u_source_tex": 1}


def create_gl_context(require: int = 330):
    """Создаёт standalone-контекст. На Linux без дисплея автоматически пробует EGL (llvmpipe/GPU)."""
    if moderngl is None:
        raise GpuUnavailableError("Пакет moderngl не установлен: pip install moderngl")
    forced = os.getenv("JCLARITY_GL_BACKEND", "").strip() or None
    backends: list[str | None] = [forced] if forced else [None]
    if not forced and sys.platform.startswith("linux"):
        backends.append("egl")
    errors: list[str] = []
    for backend in backends:
        try:
            kwargs: dict[str, Any] = {"require": require}
            if backend:
                kwargs["backend"] = backend
            return moderngl.create_standalone_context(**kwargs)
        except Exception as exc:
            errors.append(f"{backend or 'по умолчанию'}: {exc}")
    raise GpuUnavailableError(
        "Не удалось создать OpenGL 3.3 контекст для обработки на сервере.\n"
        + "\n".join(errors)
        + "\nНа Windows обновите драйвер видеокарты; на Linux без экрана установите libegl1 и mesa (llvmpipe)."
    )


# ------------------------------------------------------------------ приведение значений --
_FLOAT_VEC = {"vec2": 2, "vec3": 3, "vec4": 4}
_INT_VEC = {"ivec2": 2, "ivec3": 3, "ivec4": 4, "uvec2": 2, "uvec3": 3, "uvec4": 4, "bvec2": 2, "bvec3": 3, "bvec4": 4}
_MATS = {"mat2": 4, "mat3": 9, "mat4": 16, "mat2x2": 4, "mat3x3": 9, "mat4x4": 16}


def _as_float(v: Any) -> float:
    if v is None:
        return 0.0
    if isinstance(v, (list, tuple)):
        v = v[0] if v else 0.0
    if isinstance(v, str):
        v = 1.0 if v.lower() in ("true", "yes", "on") else 0.0 if v.lower() in ("false", "no", "off") else float(v)
    return float(v)


def _flatten(v: Any) -> list[float]:
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        out: list[float] = []
        for item in v:
            out.extend(_flatten(item))
        return out
    return [_as_float(v)]


def coerce_uniform(gl_type: str, value: Any, array_size: int | None = None) -> Any:
    """Приводит значение из JSON к типу uniform: ``float|int|bool|tuple|list``."""
    if array_size:
        return [float(x) for x in _flatten(value)]
    if gl_type == "float":
        return _as_float(value)
    if gl_type in ("int", "uint"):
        return int(round(_as_float(value)))
    if gl_type == "bool":
        return bool(_as_float(value))
    if gl_type in _FLOAT_VEC:
        n = _FLOAT_VEC[gl_type]
        vals = _flatten(value)
        if len(vals) == 1:
            vals = vals * n
        pad = 1.0 if n == 4 else 0.0
        return tuple((vals + [pad] * n)[:n])
    if gl_type in _INT_VEC:
        n = _INT_VEC[gl_type]
        vals = _flatten(value)
        if len(vals) == 1:
            vals = vals * n
        vals = (vals + [0.0] * n)[:n]
        return tuple(bool(x) for x in vals) if gl_type.startswith("b") else tuple(int(round(x)) for x in vals)
    if gl_type in _MATS:
        n = _MATS[gl_type]
        vals = _flatten(value)
        ident = {4: [1, 0, 0, 1], 9: [1, 0, 0, 0, 1, 0, 0, 0, 1], 16: [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]}[n]
        return [float(x) for x in (vals if len(vals) == n else ident)]
    return value


# -------------------------------------------------------------------------- рендерер --
@dataclass
class RenderPass:
    key: str
    fragment_source: str  # полный GLSL 3.30 (CompileResult.desktop_source)
    gl_uniforms: list[GlUniform] = field(default_factory=list)
    params: dict[str, Any] = field(default_factory=dict)
    label: str = ""


class _Prog:
    def __init__(self, ctx, source: str, key: str, vbo) -> None:
        try:
            self.prog = ctx.program(vertex_shader=DESKTOP_VERTEX, fragment_shader=source)
        except Exception as exc:
            raise RuntimeError(f"Шейдер «{key}» не скомпилировался в OpenGL: {exc}") from exc
        self.vao = ctx.vertex_array(self.prog, [(vbo, "2f", "a_pos")])
        self.members = {name: self.prog[name] for name in self.prog if isinstance(self.prog[name], moderngl.Uniform)}

    def release(self) -> None:
        for obj in (self.vao, self.prog):
            try:
                obj.release()
            except Exception:
                pass


class OffscreenRenderer:
    """Цепочка проходов на GPU. Создавать и использовать — в одном потоке."""

    def __init__(
        self,
        width: int,
        height: int,
        passes: list[RenderPass],
        *,
        flatten_bg: tuple[float, float, float] | None = None,
        ctx: Any = None,
    ) -> None:
        self.width, self.height = int(width), int(height)
        self._own_ctx = ctx is None
        self.ctx = ctx or create_gl_context()
        c = self.ctx
        self.passes = passes
        self.flatten_bg = flatten_bg

        quad = np.array([-1, -1, 1, -1, -1, 1, 1, 1], dtype="f4")
        self._vbo = c.buffer(quad.tobytes())

        def tex():
            t = c.texture((self.width, self.height), 4)
            t.filter = (moderngl.LINEAR, moderngl.LINEAR)
            t.repeat_x = False
            t.repeat_y = False
            return t

        self.tex_source = tex()
        self.tex_a, self.tex_b = tex(), tex()
        self.fbo_source = c.framebuffer(color_attachments=[self.tex_source])
        self.fbo_a = c.framebuffer(color_attachments=[self.tex_a])
        self.fbo_b = c.framebuffer(color_attachments=[self.tex_b])
        c.disable(moderngl.BLEND)
        c.disable(moderngl.DEPTH_TEST)

        self._progs: list[_Prog] = []
        try:
            for p in passes:
                self._progs.append(_Prog(c, p.fragment_source, p.key, self._vbo))
            self._flatten = _Prog(c, FLATTEN_FRAG, "flatten", self._vbo) if flatten_bg is not None else None
        except Exception:
            self.close()
            raise

    # ------------------------------------------------------------------------ uniform --
    @staticmethod
    def _set(member: Any, value: Any, array_size: int | None) -> None:
        try:
            if array_size or getattr(member, "array_length", 1) > 1:
                flat = [float(x) for x in _flatten(value)]
                member.write(struct.pack(f"{len(flat)}f", *flat))
            else:
                member.value = value
        except Exception:
            # Несовпадение типа не должно ронять весь рендер — uniform останется по умолчанию.
            pass

    def _apply_uniforms(self, rp: RenderPass, pr: _Prog, time_sec: float, frame_index: int, mouse: tuple[float, float, float, float]) -> None:
        types = {u.name: u for u in rp.gl_uniforms}
        builtin = {
            "u_time": float(time_sec),
            "u_frame": int(frame_index),
            "u_resolution": (float(self.width), float(self.height)),
            "u_mouse": tuple(float(x) for x in mouse),
        }
        for name, unit in BUILTIN_SAMPLER_UNITS.items():
            if name in pr.members:
                pr.members[name].value = unit
        extra_unit = 2
        for u in rp.gl_uniforms:
            if u.is_sampler and u.name not in BUILTIN_SAMPLER_UNITS and u.name in pr.members:
                pr.members[u.name].value = extra_unit  # дополнительные сэмплеры без текстуры → пустой юнит
                extra_unit += 1
        for name, value in builtin.items():
            if name in pr.members:
                pr.members[name].value = value
        for name, value in rp.params.items():
            member = pr.members.get(name)
            if member is None:
                # uniform-массивы moderngl называет «name[0]»
                member = pr.members.get(f"{name}[0]")
                if member is None:
                    continue
            info = types.get(name)
            coerced = coerce_uniform(info.gl_type, value, info.array_size) if info else value
            self._set(member, coerced, info.array_size if info else None)

    # --------------------------------------------------------------------------- кадр --
    def render(
        self,
        frame_rgba: np.ndarray,
        time_sec: float = 0.0,
        frame_index: int = 0,
        mouse: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0),
    ) -> np.ndarray:
        """Прогоняет кадр через все проходы. Вход/выход: ``(H, W, 4) uint8``, строки сверху вниз."""
        if frame_rgba.shape != (self.height, self.width, 4):
            raise ValueError(f"Ожидался кадр {self.width}x{self.height}x4, получено {frame_rgba.shape}.")
        self.tex_source.write(np.ascontiguousarray(frame_rgba[::-1]))

        src_tex = self.tex_source
        targets = [(self.fbo_a, self.tex_a), (self.fbo_b, self.tex_b)]
        last_fbo = self.fbo_source
        toggle = 0
        for rp, pr in zip(self.passes, self._progs):
            fbo, tex = targets[toggle]
            fbo.use()
            self.ctx.viewport = (0, 0, self.width, self.height)
            src_tex.use(0)
            self.tex_source.use(1)
            self._apply_uniforms(rp, pr, time_sec, frame_index, mouse)
            pr.vao.render(moderngl.TRIANGLE_STRIP)
            src_tex, last_fbo = tex, fbo
            toggle ^= 1

        if self._flatten is not None and self.flatten_bg is not None:
            fbo, tex = targets[toggle]
            fbo.use()
            self.ctx.viewport = (0, 0, self.width, self.height)
            src_tex.use(0)
            self._flatten.members["u_tex"].value = 0
            self._flatten.members["u_bg"].value = tuple(self.flatten_bg)
            self._flatten.vao.render(moderngl.TRIANGLE_STRIP)
            last_fbo = fbo

        raw = last_fbo.read(components=4, alignment=1)
        out = np.frombuffer(raw, dtype=np.uint8).reshape(self.height, self.width, 4)
        return np.ascontiguousarray(out[::-1])

    def close(self) -> None:
        for pr in getattr(self, "_progs", []):
            pr.release()
        if getattr(self, "_flatten", None) is not None:
            self._flatten.release()
        for name in ("fbo_source", "fbo_a", "fbo_b", "tex_source", "tex_a", "tex_b", "_vbo"):
            obj = getattr(self, name, None)
            if obj is not None:
                try:
                    obj.release()
                except Exception:
                    pass
        if self._own_ctx and getattr(self, "ctx", None) is not None:
            try:
                self.ctx.release()
            except Exception:
                pass
            self.ctx = None

    def __enter__(self) -> "OffscreenRenderer":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
