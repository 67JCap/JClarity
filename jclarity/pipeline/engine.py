"""Движок конвейера: компиляция проходов → чтение входа → GPU-рендер → запись результата.

Один и тот же ``PipelineSpec`` исполняется:
* из UI (через очередь заданий ``JobManager``),
* из REST (``/api/pipeline/execute``),
* из MCP-инструментов и AI-оркестратора.
"""

from __future__ import annotations

import dataclasses
import io
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageOps

from jclarity.compiler import CompileResult, ShaderLanguage, SlangCompiler, language_for_name, parse_param_annotations
from jclarity.config import Settings, get_settings
from jclarity.media.compositor import blank_frame, composite
from jclarity.media.exporter import open_sink, parse_hex_color, safe_stem, unique_path
from jclarity.media.ffmpeg_io import FfmpegError, VideoReader, build_timeline_audio, extract_frame
from jclarity.media.formats import FormatSpec, get_format
from jclarity.media.gpu_renderer import GpuUnavailableError, OffscreenRenderer, RenderPass, create_gl_context
from jclarity.media.probe import MediaInfo, probe_media
from jclarity.media.testcard import testcard_rgba
from jclarity.pipeline import timeline as tl
from jclarity.pipeline.models import (
    ClipResult,
    ClipSpec,
    ExportSpec,
    InputKind,
    LayerSpec,
    MediaInput,
    PipelineResult,
    PipelineSpec,
    ShaderPassSpec,
    TimelineMode,
)
from jclarity.tools_locator import find_ffmpeg

ProgressCallback = Callable[[int, int, str], None]
ClipCallback = Callable[[int, int, str], None]
SHADER_EXTENSIONS = (".slang", ".glsl")


class PipelineCancelled(Exception):
    """Обработка отменена пользователем."""


class PipelineError(Exception):
    """Ошибка конфигурации/выполнения с понятным сообщением для пользователя."""


# ------------------------------------------------------------------------- изображения --
def load_image_rgba(path: Path) -> np.ndarray:
    """Загружает изображение как ``(H, W, 4) uint8`` с учётом EXIF-ориентации и палитр/16-бит."""
    with Image.open(path) as im:
        try:
            im = ImageOps.exif_transpose(im)
        except Exception:
            pass
        if getattr(im, "n_frames", 1) > 1:
            im.seek(0)
        if im.mode in ("I;16", "I;16L", "I;16B", "I"):
            arr = np.asarray(im, dtype=np.uint32)
            arr8 = (arr >> 8 if im.mode.startswith("I;16") else np.clip(arr, 0, 255)).astype(np.uint8)
            return np.stack([arr8, arr8, arr8, np.full_like(arr8, 255)], axis=-1)
        if im.mode == "F":
            arr8 = np.clip(np.asarray(im) * 255.0, 0, 255).astype(np.uint8)
            return np.stack([arr8, arr8, arr8, np.full_like(arr8, 255)], axis=-1)
        return np.asarray(im.convert("RGBA"), dtype=np.uint8).copy()


def resize_rgba(frame: np.ndarray, width: int, height: int) -> np.ndarray:
    if frame.shape[1] == width and frame.shape[0] == height:
        return frame
    im = Image.fromarray(frame, "RGBA")
    # Предумножение альфы убирает «ореолы» по краям прозрачных областей при масштабировании.
    arr = np.asarray(im, dtype=np.float32)
    a = arr[..., 3:4] / 255.0
    arr[..., :3] *= a
    pm = Image.fromarray(arr.astype(np.uint8), "RGBA").resize((width, height), Image.Resampling.LANCZOS)
    out = np.asarray(pm, dtype=np.float32)
    a2 = np.maximum(out[..., 3:4] / 255.0, 1e-6)
    out[..., :3] = np.clip(out[..., :3] / a2, 0, 255)
    return out.astype(np.uint8)


def compute_output_size(src_w: int, src_h: int, export: ExportSpec, fmt: FormatSpec, *, adjust_even: bool = True) -> tuple[int, int]:
    if export.width and export.height:
        w, h = export.width, export.height
    elif export.width:
        w, h = export.width, round(src_h * export.width / max(1, src_w))
    elif export.height:
        w, h = round(src_w * export.height / max(1, src_h)), export.height
    else:
        w, h = round(src_w * export.scale), round(src_h * export.scale)
    w, h = max(16, int(w)), max(16, int(h))
    if adjust_even and (fmt.even_dims or fmt.category == "video"):
        w += w % 2
        h += h % 2
    return w, h


def fit_contain(frame: np.ndarray, width: int, height: int) -> np.ndarray:
    """Вписывает кадр в ``width × height`` с сохранением пропорций; свободные поля — непрозрачный чёрный."""
    fh, fw = frame.shape[:2]
    if (fw, fh) == (width, height):
        return frame
    scale = min(width / fw, height / fh)
    nw, nh = max(1, round(fw * scale)), max(1, round(fh * scale))
    canvas = np.zeros((height, width, 4), dtype=np.uint8)
    canvas[..., 3] = 255
    x0, y0 = (width - nw) // 2, (height - nh) // 2
    canvas[y0 : y0 + nh, x0 : x0 + nw] = resize_rgba(frame, nw, nh)
    return canvas


def fit_rgba(frame: np.ndarray, width: int, height: int, fit: str) -> np.ndarray:
    return fit_contain(frame, width, height) if fit == "contain" else resize_rgba(frame, width, height)


def _contain_dims(src_w: int, src_h: int, width: int, height: int, scale: float = 1.0) -> tuple[int, int]:
    """Целевой размер клипа с сохранением пропорций и масштабом ``scale`` относительно вписанного в ``width × height``."""
    ca = width / max(1, height)
    sa = src_w / max(1, src_h)
    sx, sy = 1.0, 1.0
    if abs(sa - ca) > 1e-4:
        if sa > ca:
            sy = ca / sa
        else:
            sx = sa / ca
    return max(1, round(width * sx * scale)), max(1, round(height * sy * scale))


def _place_on_canvas(
    frame: np.ndarray, width: int, height: int, x: float = 0.0, y: float = 0.0, rotation: float = 0.0
) -> np.ndarray:
    """Поворачивает (если ``rotation != 0``) и размещает кадр на ``width × height`` со смещением ``(x, y)`` в долях холста."""
    if abs(rotation) > 1e-4:
        from PIL import Image
        img = Image.fromarray(frame, "RGBA").rotate(-float(rotation), resample=Image.BICUBIC, expand=True)
        frame = np.asarray(img)
    fh, fw = frame.shape[:2]
    dx = (width - fw) // 2 + round(x * width)
    dy = (height - fh) // 2 + round(y * height)
    if (fw, fh) == (width, height) and dx == 0 and dy == 0:
        return frame
    canvas = np.zeros((height, width, 4), dtype=np.uint8)
    sx0, sy0 = max(0, -dx), max(0, -dy)
    dx0, dy0 = max(0, dx), max(0, dy)
    cw, ch = min(fw - sx0, width - dx0), min(fh - sy0, height - dy0)
    if cw > 0 and ch > 0:
        canvas[dy0 : dy0 + ch, dx0 : dx0 + cw] = frame[sy0 : sy0 + ch, sx0 : sx0 + cw]
    return canvas


def procedural_frame(pattern: str, src_w: int, src_h: int, width: int, height: int, fit: str) -> np.ndarray:
    """Кадр тест-карты ``width × height``.

    Тест-карта — генератор, поэтому рисуется сразу в нужном разрешении, а не масштабируется из картинки. Если же
    пропорции клипа (``src_w × src_h``) не совпадают с кадром, а режим — ``contain``, она вписывается с чёрными полями,
    как фото и видео: у клипа есть собственный размер, и «клипы другого размера вписываются» относится ко всем клипам.
    """
    if fit != "contain":
        return testcard_rgba(width, height, pattern)
    scale = min(width / src_w, height / src_h)
    nw, nh = max(1, round(src_w * scale)), max(1, round(src_h * scale))
    if abs(nw - width) <= 1 and abs(nh - height) <= 1:        # пропорции те же (с точностью до пикселя округления)
        return testcard_rgba(width, height, pattern)
    canvas = np.zeros((height, width, 4), dtype=np.uint8)
    canvas[..., 3] = 255
    x0, y0 = (width - nw) // 2, (height - nh) // 2
    canvas[y0 : y0 + nh, x0 : x0 + nw] = testcard_rgba(nw, nh, pattern)
    return canvas


# ------------------------------------------------------------------------------- композитор --
class _EndOfVideo(Exception):
    """Видео-источник закончился раньше ожидаемого (одиночный клип: запись просто обрывается, как в версии 0.2)."""

    def __init__(self, processed: int) -> None:
        super().__init__(processed)
        self.processed = processed


@dataclass
class CompiledTimeline:
    """Скомпилированные цепочки: у каждого клипа своя, плюс общие проходы поверх композиции."""

    chains: dict[str, list[RenderPass]] = field(default_factory=dict)
    master: list[RenderPass] = field(default_factory=list)
    results: list[CompileResult] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def passes_total(self) -> int:
        return sum(len(c) for c in self.chains.values()) + len(self.master)


class _Slot:
    """Открытый клип: рендерер его цепочки + источник кадров (читатель видео или неподвижный кадр)."""

    def __init__(
        self,
        plan: tl.ClipPlan,
        chain: list[RenderPass],
        *,
        width: int,
        height: int,
        fps: float,
        ctx: Any,
        fit: str,
        flatten_bg: tuple[float, float, float] | None,
        single_frame: bool,
        local_start: float,
    ) -> None:
        self.plan = plan
        self.renderer: OffscreenRenderer | None = None
        self.last: np.ndarray | None = None
        self.exhausted = False
        self._reader: VideoReader | None = None
        self._iter: Any = None
        self._still: np.ndarray | None = None
        self._width, self._height = width, height
        self._scale = float(getattr(plan.spec, "scale", 1.0) or 1.0)
        self._x = float(getattr(plan.spec, "x", 0.0) or 0.0)
        self._y = float(getattr(plan.spec, "y", 0.0) or 0.0)
        self._rotation = float(getattr(plan.spec, "rotation", 0.0) or 0.0)
        self._scaled_canvas = fit == "contain" and (
            abs(self._scale - 1.0) > 1e-4 or abs(self._x) > 1e-4 or abs(self._y) > 1e-4 or abs(self._rotation) > 1e-4
        )
        try:
            # Клип без проходов и без «запекания» альфы не нуждается в GPU: кадр проходит как есть.
            if chain or flatten_bg is not None:
                self.renderer = OffscreenRenderer(width, height, chain, flatten_bg=flatten_bg, ctx=ctx)
            inp = plan.spec.input
            if self._scaled_canvas:
                tw, th = _contain_dims(plan.src_w, plan.src_h, width, height, self._scale)
                if plan.kind == "procedural":
                    self._still = _place_on_canvas(testcard_rgba(tw, th, inp.test_pattern), width, height, self._x, self._y, self._rotation)
                elif plan.kind == "image":
                    assert plan.path is not None
                    self._still = _place_on_canvas(resize_rgba(load_image_rgba(plan.path), tw, th), width, height, self._x, self._y, self._rotation)
                else:
                    assert plan.path is not None and plan.info is not None
                    info, at = plan.info, plan.start + local_start
                    if single_frame:
                        self._still = _place_on_canvas(
                            extract_frame(
                                plan.path, tw, th, at, color_space=info.color_space, src_height=info.height, fit="stretch"
                            ),
                            width, height, self._x, self._y, self._rotation,
                        )
                    else:
                        self._reader = VideoReader(
                            plan.path, tw, th, start_sec=at, duration_sec=max(plan.duration - local_start, 1.0 / fps),
                            fps=fps, color_space=info.color_space, src_height=info.height, fit="stretch",
                        )
                        self._iter = iter(self._reader)
            elif plan.kind == "procedural":
                self._still = procedural_frame(inp.test_pattern, plan.src_w, plan.src_h, width, height, fit)
            elif plan.kind == "image":
                assert plan.path is not None
                self._still = fit_rgba(load_image_rgba(plan.path), width, height, fit)
            else:
                assert plan.path is not None and plan.info is not None
                info, at = plan.info, plan.start + local_start
                if single_frame:
                    self._still = extract_frame(
                        plan.path, width, height, at, color_space=info.color_space, src_height=info.height, fit=fit
                    )
                else:
                    self._reader = VideoReader(
                        plan.path, width, height, start_sec=at, duration_sec=max(plan.duration - local_start, 1.0 / fps),
                        fps=fps, color_space=info.color_space, src_height=info.height, fit=fit,
                    )
                    self._iter = iter(self._reader)
        except BaseException:
            self.close()
            raise

    def next_source(self) -> np.ndarray | None:
        """Следующий кадр источника; ``None`` — видео закончилось (последний кадр хранится в ``last``)."""
        if self._still is not None:
            return self._still
        if self.exhausted:
            return None
        try:
            frame = next(self._iter)
        except StopIteration:
            self.exhausted = True
            return None
        self.last = _place_on_canvas(frame, self._width, self._height, self._x, self._y, self._rotation) if self._scaled_canvas else frame
        return self.last

    def render(self, frame: np.ndarray, media_time: float, index: int) -> np.ndarray:
        return self.renderer.render(frame, media_time, index) if self.renderer is not None else frame

    def close(self) -> None:
        if self._reader is not None:
            self._reader.close()
            self._reader = None
        if self.renderer is not None:
            self.renderer.close()
            self.renderer = None


class _Composer:
    """Собирает итоговый кадр таймлайна: кадры клипов → проходы клипов → наложение слоёв → общие проходы.

    Клипы открываются лениво — на своём первом кадре — и закрываются, когда проходят; одновременно открыты
    только клипы, видимые в текущий момент (по одному на слой).
    ``simple`` — режим одиночного клипа без наложения: «запекание» альфы делает сам рендерер клипа
    (ровно как в версии 0.2, без лишних проходов по GPU).
    """

    def __init__(
        self,
        plans: list[tl.ClipPlan],
        chains: dict[str, list[RenderPass]],
        master: list[RenderPass],
        *,
        width: int,
        height: int,
        fps: float,
        ctx: Any,
        flatten_bg: tuple[float, float, float] | None,
        fit: str,
        single_frame: bool,
        simple: bool,
        hold_last: bool,
    ) -> None:
        self.plans, self.chains = plans, chains
        self.width, self.height, self.fps = width, height, fps
        self.ctx, self.flatten_bg, self.fit = ctx, flatten_bg, fit
        self.single_frame, self.simple, self.hold_last = single_frame, simple, hold_last
        self.multi = len(plans) > 1
        self.slots: dict[str, _Slot] = {}
        self.counts: dict[str, int] = {}
        self.warnings: list[str] = []
        self._frozen: set[str] = set()
        self._active: list[tuple[tl.ClipPlan, np.ndarray]] = []
        self.master: OffscreenRenderer | None = None
        if not simple and (master or flatten_bg is not None):
            self.master = OffscreenRenderer(width, height, master, flatten_bg=flatten_bg, ctx=ctx)

    def _prefix(self, p: tl.ClipPlan) -> str:
        return f"Клип «{p.label}»: " if self.multi else ""

    def _open(self, p: tl.ClipPlan, fi: int) -> _Slot:
        slot = _Slot(
            p, self.chains.get(p.spec.id, []), width=self.width, height=self.height, fps=self.fps, ctx=self.ctx,
            fit=self.fit, flatten_bg=self.flatten_bg if self.simple else None, single_frame=self.single_frame,
            local_start=max(0.0, (fi - p.first_frame) / self.fps),
        )
        self.slots[p.spec.id] = slot
        return slot

    def frame(self, fi: int) -> np.ndarray:
        """Итоговый кадр номер ``fi`` (строки сверху вниз, RGBA)."""
        for cid in [c for c, s in self.slots.items() if s.plan.end_frame <= fi]:
            self.slots.pop(cid).close()
        acc: np.ndarray | None = None
        self._active = []
        for p in tl.active_at(self.plans, fi):
            slot = self.slots.get(p.spec.id) or self._open(p, fi)
            src = slot.next_source()
            if src is None:
                if slot.last is None:
                    raise PipelineError(f"{self._prefix(p)}Видео не содержит кадров в выбранном диапазоне.")
                if not self.hold_last:
                    raise _EndOfVideo(self.counts.get(p.spec.id, 0))
                src = slot.last
                if p.spec.id not in self._frozen:
                    self._frozen.add(p.spec.id)
                    self.warnings.append(f"{self._prefix(p)}видео закончилось раньше ожидаемого — последний кадр удерживается до конца клипа.")
            local = fi - p.first_frame
            out = slot.render(src, p.start + local / self.fps, local)
            self._active.append((p, src))
            self.counts[p.spec.id] = self.counts.get(p.spec.id, 0) + 1
            acc = composite(acc, out, p.layer.opacity, p.layer.blend.value)
        if acc is None:
            acc = blank_frame(self.width, self.height)  # пропуск между клипами
        if self.master is not None:
            acc = self.master.render(acc, fi / self.fps, fi)
        return acc

    def raw_frame(self) -> np.ndarray:
        """Наложение слоёв БЕЗ каких-либо проходов — «оригинал» для сравнения (после ``frame``)."""
        acc: np.ndarray | None = None
        for p, src in self._active:
            acc = composite(acc, src, p.layer.opacity, p.layer.blend.value)
        return acc if acc is not None else blank_frame(self.width, self.height)

    def close(self) -> None:
        for slot in self.slots.values():
            slot.close()
        self.slots.clear()
        if self.master is not None:
            self.master.close()
            self.master = None


@dataclass
class _RunState:
    """Всё, что нужно экспорту: заранее подготовленный план и каналы связи с заданием."""

    spec: PipelineSpec
    fmt: FormatSpec
    plans: list[tl.ClipPlan]
    compiled: CompiledTimeline
    ctx: Any
    warnings: list[str]
    report: Callable[..., None]
    check: Callable[[], None]
    on_clip: ClipCallback | None
    files_done: list[Path]
    clip_results: list[ClipResult]
    temp_files: list[Path]


# ----------------------------------------------------------------------------- движок --
class PipelineEngine:
    def __init__(self, compiler: SlangCompiler | None = None, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self.compiler = compiler or SlangCompiler()

    # ------------------------------------------------------------------------ шейдеры --
    @property
    def shaders_dir(self) -> Path:
        return self.settings.shaders_dir

    def shader_path(self, name: str) -> Path:
        """Безопасный путь к шейдеру по имени файла (без подкаталогов и «..»)."""
        clean = Path(name.replace("\\", "/")).name
        if not clean or clean.startswith(".") or Path(clean).suffix.lower() not in SHADER_EXTENSIONS:
            raise PipelineError(f"Недопустимое имя шейдера «{name}». Допустимы файлы {', '.join(SHADER_EXTENSIONS)}.")
        return self.shaders_dir / clean

    def list_shaders(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if not self.shaders_dir.is_dir():
            return out
        for p in sorted(self.shaders_dir.iterdir(), key=lambda x: x.name.lower()):
            if not p.is_file() or p.suffix.lower() not in SHADER_EXTENSIONS or p.name.startswith("."):
                continue
            try:
                src = p.read_text(encoding="utf-8")
            except OSError:
                continue
            desc = ""
            for line in src.splitlines():
                s = line.strip()
                if s.startswith("//") and "@param" not in s:
                    desc = s.lstrip("/ ").strip()
                    if desc:
                        break
            out.append(
                {
                    "name": p.name,
                    "language": language_for_name(p.name).value,
                    "description": desc,
                    "params": [q.model_dump() for q in parse_param_annotations(src)],
                    "size_bytes": p.stat().st_size,
                    "mtime": p.stat().st_mtime,
                }
            )
        return out

    def list_available_shaders(self) -> list[str]:
        """Имена шейдеров (совместимость с версией 0.1)."""
        return [s["name"] for s in self.list_shaders()]

    def read_shader(self, name: str) -> str:
        path = self.shader_path(name)
        if not path.is_file():
            raise PipelineError(f"Шейдер «{name}» не найден.")
        return path.read_text(encoding="utf-8")

    # ------------------------------------------------------------------- компиляция --
    def compile_pass(self, p: ShaderPassSpec) -> CompileResult:
        if p.source:
            lang = p.language or (language_for_name(p.shader_name) if p.shader_name else ShaderLanguage.SLANG)
            return self.compiler.compile(p.source, language=lang, filename_hint=p.id)
        path = self.shader_path(p.shader_name)
        if not path.is_file():
            raise PipelineError(f"Шейдер «{p.shader_name}» не найден в папке {self.shaders_dir}.")
        return self.compiler.compile_file(path)

    def _compile_chain(
        self, specs: list[ShaderPassSpec], memo: dict[Any, CompileResult], prefix: str = ""
    ) -> tuple[list[RenderPass], list[CompileResult], list[str]]:
        """Компилирует включённые проходы одной цепочки. ``memo`` — общий кэш на задание: один и тот же шейдер
        в нескольких клипах компилируется один раз."""
        passes: list[RenderPass] = []
        results: list[CompileResult] = []
        errors: list[str] = []
        for p in specs:
            if not p.enabled:
                continue
            label = p.shader_name or p.id
            key = (p.shader_name, p.source, p.language)
            try:
                res = memo.get(key)
                if res is None:
                    res = memo[key] = self.compile_pass(p)
            except PipelineError as exc:
                errors.append(f"{prefix}{exc}")
                continue
            results.append(res)
            if not res.success:
                errors.append(f"{prefix}Шейдер «{label}»: {res.error_summary() or 'ошибка компиляции'}")
                continue
            # Значения по умолчанию из @param, затем — явные значения запроса.
            params: dict[str, Any] = {u.name: u.default for u in res.uniforms if u.declared}
            params.update(p.params)
            passes.append(RenderPass(key=p.id, fragment_source=res.desktop_source, gl_uniforms=res.gl_uniforms, params=params, label=label))
        return passes, results, errors

    def build_render_passes(self, spec: PipelineSpec) -> tuple[list[RenderPass], list[CompileResult], list[str]]:
        """Компилирует включённые проходы ``spec.passes``. Возвращает (проходы, результаты, ошибки)."""
        return self._compile_chain(spec.passes, {})

    def build_chains(self, spec: PipelineSpec) -> CompiledTimeline:
        """Компилирует цепочки всех отображаемых клипов и общие проходы таймлайна."""
        memo: dict[Any, CompileResult] = {}
        out = CompiledTimeline()
        master, results, errors = self._compile_chain(spec.master_passes(), memo)
        out.master, out.results, out.errors = master, results, errors
        for clip, _li, _layer in self._rendered_clips(spec):
            prefix = f"Клип «{clip.name or clip.id}»: " if spec.is_timeline else ""
            own, res, errs = self._compile_chain(clip.passes, memo, prefix)
            out.chains[clip.id] = own
            out.results += res
            out.errors += errs
        return out

    # --------------------------------------------------------------------------- таймлайн --
    @staticmethod
    def _rendered_clips(spec: PipelineSpec) -> list[tuple[ClipSpec, int, LayerSpec]]:
        """Клипы, которые попадут в результат: включённые и лежащие на видимых слоях (с номером слоя)."""
        layers = spec.layer_specs()
        index = {ly.id: i for i, ly in enumerate(layers)}
        out: list[tuple[ClipSpec, int, LayerSpec]] = []
        for c in spec.timeline():
            if not c.enabled:
                continue
            li = index.get(c.layer, 0) if c.layer else 0
            if layers[li].visible:
                out.append((c, li, layers[li]))
        return out

    def _plan_clip(
        self,
        clip: ClipSpec,
        ordinal: int,
        layer_index: int,
        layer: LayerSpec,
        warnings: list[str],
        *,
        single_frame: bool,
        duration_override: float | None,
        multi: bool,
    ) -> tl.ClipPlan:
        inp = clip.input
        kind, path, info = self.resolve_input(inp, warnings)
        start = float(inp.start_sec or 0.0)
        if kind == "video":
            assert info is not None
            src_w, src_h = info.width, info.height
            start, dur = tl.video_range(inp, info.duration_sec or 0.0)
            if not single_frame and dur <= 0:
                raise PipelineError("Длительность выбранного диапазона видео равна нулю.")
        else:
            if kind == "procedural":
                src_w, src_h = inp.width, inp.height
            else:
                assert info is not None
                src_w, src_h = info.width, info.height
            dur = float(duration_override or inp.duration_sec)
            if single_frame and start > 0 and not multi:
                warnings.append("start_sec игнорируется для статичного источника.")
        return tl.ClipPlan(
            index=ordinal, spec=clip, layer_index=layer_index, layer=layer, kind=kind, path=path, info=info,
            src_w=src_w, src_h=src_h, start=start, duration=dur,
        )

    def plan_timeline(
        self, spec: PipelineSpec, warnings: list[str], errors: list[str] | None = None, *, single_frame: bool = False
    ) -> list[tl.ClipPlan]:
        """Разрешает клипы: находит и измеряет источники, считает длительности и позиции, ищет пересечения.

        ``errors=None`` — первая же ошибка поднимается как ``PipelineError`` (исполнение);
        иначе ошибки собираются в список (проверка/сводка).
        """
        multi = spec.is_timeline
        entries = self._rendered_clips(spec)

        def fail(msg: str) -> None:
            if errors is None:
                raise PipelineError(msg)
            errors.append(msg)

        if not entries:
            fail("На таймлайне нет ни одного включённого клипа на видимом слое.")
            return []
        duration_override = None if multi else spec.export.duration_sec
        plans: list[tl.ClipPlan] = []
        for ordinal, (clip, li, layer) in enumerate(entries):
            prefix = f"Клип «{clip.name or clip.id}»: " if multi else ""
            local_warnings: list[str] = []
            try:
                plan = self._plan_clip(
                    clip, ordinal, li, layer, local_warnings, single_frame=single_frame,
                    duration_override=duration_override, multi=multi,
                )
            except PipelineError as exc:
                fail(f"{prefix}{exc}")
                continue
            warnings.extend(f"{prefix}{w}" for w in local_warnings)
            plans.append(plan)
        # Позиции: клипы без offset_sec встают подряд на своём слое (в порядке списка).
        offsets = tl.resolve_offsets([(p.spec, p.layer_index, p.duration) for p in plans])
        for p, off in zip(plans, offsets):
            p.offset = off
        for problem in tl.find_overlaps(plans):
            fail(problem)
        return plans

    @staticmethod
    def _output_fps(plans: list[tl.ClipPlan], exp: ExportSpec) -> float:
        """Частота кадров результата: из настроек, иначе — первого видео, иначе — первого клипа, иначе 30."""
        if exp.fps:
            return float(exp.fps)
        for p in plans:
            if p.kind == "video" and p.info and p.info.fps:
                return float(p.info.fps)
        return float(plans[0].spec.input.fps or 30.0) if plans else 30.0

    # ------------------------------------------------------------------------- вход --
    def resolve_input_path(self, path: str | None) -> Path:
        if not path:
            raise PipelineError("Не указан путь к входному файлу (input.path).")
        raw = Path(path).expanduser()
        candidates = [raw]
        if not raw.is_absolute():
            candidates += [
                self.settings.resolve_path(raw),
                self.settings.uploads_dir / raw,
                self.settings.uploads_dir / raw.name,
                self.settings.outputs_dir / raw.name,
            ]
        for c in candidates:
            if c.is_file():
                return c.resolve()
        raise PipelineError(f"Входной файл не найден: {path}")

    def resolve_input(self, inp: MediaInput, warnings: list[str]) -> tuple[str, Path | None, MediaInfo | None]:
        """Возвращает (kind, путь, info). kind ∈ {procedural, image, video}."""
        if inp.kind == InputKind.PROCEDURAL:
            return "procedural", None, None
        path = self.resolve_input_path(inp.path)
        info = probe_media(path)
        if info.kind == "unknown":
            raise PipelineError(f"Не удалось распознать файл «{path.name}»: {info.note or 'неподдерживаемый формат'}.")
        if inp.kind in (InputKind.IMAGE, InputKind.VIDEO) and info.kind != inp.kind.value:
            warnings.append(f"Файл «{path.name}» оказался {('видео' if info.kind == 'video' else 'изображением')} — тип определён автоматически.")
        return info.kind, path, info

    # ---------------------------------------------------------------------- проверка --
    def validate(self, spec: PipelineSpec) -> dict[str, Any]:
        """Проверка конвейера без рендера: компиляция, наличие входов, пересечения клипов, доступность формата."""
        warnings: list[str] = []
        compiled = self.build_chains(spec)
        errors = list(compiled.errors)
        fmt = get_format(spec.export.format)
        if not fmt.available:
            errors.append(f"Формат «{fmt.label}» недоступен: {fmt.unavailable_reason}.")
        elif fmt.backend == "ffmpeg" and not find_ffmpeg():
            errors.append("FFmpeg не найден.")
        plan_errors: list[str] = []
        plans = self.plan_timeline(spec, warnings, plan_errors, single_frame=fmt.category == "image")
        errors += plan_errors
        if any(p.kind == "video" for p in plans) and not find_ffmpeg():
            errors.append("Для видео-входа нужен FFmpeg.")
        for r in compiled.results:
            for d in r.diagnostics:
                if d.severity == "warning":
                    warnings.append(f"{d.message}")
        first = plans[0] if plans else None
        duration = tl.timeline_duration(plans)
        return {
            "valid": not errors,
            "errors": errors,
            "warnings": warnings,
            "input_kind": first.kind if first else "procedural",
            "input": first.info.model_dump() if first and first.info else None,
            "passes": [{"id": p.id, "shader": p.shader_name or "(inline)", "enabled": p.enabled} for p in spec.passes],
            "timeline": spec.is_timeline,
            "duration_sec": round(duration, 4),
            "clips": tl.describe(plans),
        }

    def describe_timeline(self, spec: PipelineSpec) -> dict[str, Any]:
        """Сводка таймлайна: слои, клипы с позициями и диапазонами, общая длительность, размер результата."""
        warnings: list[str] = []
        errors: list[str] = []
        fmt = get_format(spec.export.format)
        plans = self.plan_timeline(spec, warnings, errors, single_frame=fmt.category == "image")
        fps = self._output_fps(plans, spec.export) if plans else 0.0
        out: dict[str, Any] = {"fps": fps, "width": 0, "height": 0}
        if plans:
            tl.finalize(plans, fps, legacy_single=not spec.is_timeline)
            ref = min(plans, key=lambda p: (p.offset, p.layer_index))
            out["width"], out["height"] = compute_output_size(ref.src_w, ref.src_h, spec.export, fmt)
        layers = []
        for i, ly in enumerate(spec.layer_specs()):
            layers.append(
                {
                    "index": i, "id": ly.id, "name": ly.name or f"V{i + 1}", "visible": ly.visible, "muted": ly.muted,
                    "opacity": ly.opacity, "blend": ly.blend.value, "locked": ly.locked,
                    "clips": [p.spec.id for p in plans if p.layer_index == i],
                }
            )
        return {
            "layers": layers,
            "clips": tl.describe(plans),
            "duration_sec": round(tl.timeline_duration(plans), 4),
            "total_frames": max((p.end_frame for p in plans), default=0),
            "output": out,
            "master_passes": [p.shader_name or p.id for p in spec.master_passes()],
            "errors": errors,
            "warnings": warnings,
        }

    # ---------------------------------------------------------------------- выполнение --
    def execute(
        self,
        spec: PipelineSpec,
        progress: ProgressCallback | None = None,
        cancel: threading.Event | None = None,
        on_clip: ClipCallback | None = None,
    ) -> PipelineResult:
        t0 = time.perf_counter()
        warnings: list[str] = []
        files_done: list[Path] = []
        clip_results: list[ClipResult] = []
        temp_files: list[Path] = []
        ctx = None

        def report(done: int, total: int, msg: str = "") -> None:
            if progress:
                progress(done, total, msg)

        def check_cancel() -> None:
            if cancel is not None and cancel.is_set():
                raise PipelineCancelled()

        def elapsed() -> float:
            return round(time.perf_counter() - t0, 3)

        try:
            report(0, 0, "Компиляция шейдеров…")
            compiled = self.build_chains(spec)
            if compiled.errors:
                return PipelineResult(success=False, errors=compiled.errors, warnings=warnings, elapsed_sec=time.perf_counter() - t0)
            check_cancel()

            fmt = get_format(spec.export.format)
            if not fmt.available:
                raise PipelineError(f"Формат «{fmt.label}» недоступен: {fmt.unavailable_reason}.")
            if fmt.backend == "ffmpeg" and not find_ffmpeg():
                raise PipelineError("FFmpeg не найден — установите его для экспорта видео и анимации.")

            plans = self.plan_timeline(spec, warnings, single_frame=fmt.category == "image")
            if any(p.kind == "video" for p in plans) and not find_ffmpeg():
                raise PipelineError("FFmpeg не найден — он нужен для чтения видео.")

            check_cancel()
            ctx = create_gl_context()
            separate = spec.export.timeline_mode == TimelineMode.SEPARATE and len(plans) > 1
            run = _RunState(spec, fmt, plans, compiled, ctx, warnings, report, check_cancel, on_clip, files_done, clip_results, temp_files)
            result = self._export_separate(run) if separate else self._export_joined(run)
            result.elapsed_sec = elapsed()
            return result
        except PipelineCancelled:
            return PipelineResult(
                success=False, cancelled=True, errors=["Обработка отменена."], warnings=warnings, elapsed_sec=elapsed(),
                files=[str(f) for f in files_done], output_path=str(files_done[0]) if files_done else None, clips=clip_results,
            )
        except (PipelineError, FfmpegError, GpuUnavailableError, RuntimeError, OSError, ValueError) as exc:
            return PipelineResult(
                success=False, errors=[str(exc)], warnings=warnings, elapsed_sec=elapsed(),
                files=[str(f) for f in files_done], output_path=str(files_done[0]) if files_done else None, clips=clip_results,
            )
        finally:
            for f in temp_files:
                f.unlink(missing_ok=True)
            if ctx is not None:
                try:
                    ctx.release()
                except Exception:
                    pass

    # --- общий результат -------------------------------------------------------------------------
    def _audio_setup(
        self, run: "_RunState", plans: list[tl.ClipPlan], *, single_frame: bool, total_duration: float, direct: bool
    ) -> tuple[Path | None, float, float | None]:
        """Источник звука для кодека: ``(файл, начало, длительность)``. ``direct`` — один клип с нуля: берём звук прямо
        из его файла; иначе сводим звук всех клипов в один WAV."""
        exp, fmt = run.spec.export, run.fmt
        audible = [p for p in plans if p.has_audio and not p.layer.muted]
        if not exp.preserve_audio or single_frame:
            return None, 0.0, None
        if audible and not fmt.audio:
            run.warnings.append(f"Формат «{fmt.label}» не содержит звук — аудиодорожка не сохранена.")
            return None, 0.0, None
        if not audible:
            return None, 0.0, None
        if direct and len(audible) == 1:
            p = audible[0]
            return p.path, p.start, p.duration
        tmp_dir = self.settings.cache_dir / "tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        tmp = tmp_dir / f"audio_{int(time.time() * 1000)}_{threading.get_ident()}.wav"
        run.temp_files.append(tmp)
        run.report(0, 0, "Сборка звука…")
        build_timeline_audio([(p.path, p.start, p.duration, p.offset) for p in audible], total_duration, tmp)  # type: ignore[misc]
        return tmp, 0.0, None

    def _export_joined(self, run: "_RunState") -> PipelineResult:
        """Весь таймлайн — один файл: слои накладываются, поверх композиции идут общие проходы."""
        spec, fmt, plans, compiled = run.spec, run.fmt, run.plans, run.compiled
        exp = spec.export
        timeline_mode = spec.is_timeline
        single_frame = fmt.category == "image"

        ref = min(plans, key=lambda p: (p.offset, p.layer_index))
        width, height = compute_output_size(ref.src_w, ref.src_h, exp, fmt)
        if (width, height) != compute_output_size(ref.src_w, ref.src_h, exp, fmt, adjust_even=False):
            run.warnings.append(f"Размер скорректирован до чётного: {width}×{height} (требование кодека).")
        out_fps = self._output_fps(plans, exp)
        timeline_frames = tl.finalize(plans, out_fps, legacy_single=not timeline_mode)
        if single_frame:
            t = float(exp.frame_at_sec or 0.0) if timeline_mode else 0.0
            frame_numbers: range | list[int] = [min(timeline_frames - 1, max(0, int(t * out_fps + 1e-6)))]
        else:
            frame_numbers = range(timeline_frames)
        total = len(frame_numbers)

        flatten_bg = None
        if not fmt.alpha:
            # Формат без прозрачности: альфа «запекается» на цветную подложку прямо на GPU.
            r, g, b = parse_hex_color(exp.background)
            flatten_bg = (r / 255.0, g / 255.0, b / 255.0)

        simple = len(plans) == 1 and plans[0].offset == 0.0 and not compiled.master and plans[0].layer.opacity >= 1.0
        stem = safe_stem(exp.output_name)
        out_path = unique_path(self.settings.outputs_dir, stem, fmt.extension, exp.overwrite)

        run.check()
        run.report(0, total, "Запуск GPU-рендера…")
        composer = _Composer(
            plans, compiled.chains, compiled.master, width=width, height=height, fps=out_fps, ctx=run.ctx,
            flatten_bg=flatten_bg, fit="contain" if timeline_mode else "stretch", single_frame=single_frame,
            simple=simple, hold_last=timeline_mode,
        )
        sink = None
        try:
            audio_src, audio_start, audio_dur = self._audio_setup(
                run, plans, single_frame=single_frame, total_duration=timeline_frames / out_fps, direct=simple,
            )
            sink = open_sink(
                fmt, exp, out_path, width, height, out_fps,
                audio_src=audio_src, audio_start=audio_start, audio_duration=audio_dur,
            )
            processed = 0
            run.report(0, total, "Обработка кадров…")
            try:
                for fi in frame_numbers:
                    run.check()
                    sink.write(composer.frame(fi))
                    processed += 1
                    if processed % 3 == 0 or processed == total:
                        run.report(processed, total, "Обработка кадров…")
            except _EndOfVideo:
                run.warnings.append(f"Видео закончилось раньше ожидаемого: записано {processed} из {total} кадров.")
            run.warnings.extend(composer.warnings)

            run.report(processed, total, "Завершение записи…")
            files = sink.close()
            sink = None
            run.files_done.extend(files)
            size = sum(f.stat().st_size for f in files if f.exists())
            for p in plans:
                run.clip_results.append(
                    ClipResult(
                        clip_id=p.spec.id, name=p.label, index=p.index, success=True,
                        frames_processed=composer.counts.get(p.spec.id, 0), duration_sec=round(p.duration, 4),
                        start_sec=round(p.offset, 4), width=width, height=height,
                    )
                )
            return PipelineResult(
                success=True,
                output_path=str(files[0]),
                files=[str(f) for f in files],
                warnings=run.warnings,
                passes_executed=compiled.passes_total,
                frames_processed=processed,
                format=fmt.id,
                size_bytes=size,
                width=width,
                height=height,
                fps=out_fps if not single_frame else 0.0,
                duration_sec=round(processed / out_fps, 3) if not single_frame else 0.0,
                clips=run.clip_results,
            )
        finally:
            composer.close()
            if sink is not None:
                try:
                    sink.abort()
                except Exception:
                    pass

    def _export_separate(self, run: "_RunState") -> PipelineResult:
        """Каждый клип — отдельный файл. Слои не накладываются, но собственные и общие проходы применяются."""
        spec, fmt, plans, compiled = run.spec, run.fmt, run.plans, run.compiled
        exp = spec.export
        single_frame = fmt.category == "image"
        flatten_bg = None
        if not fmt.alpha:
            r, g, b = parse_hex_color(exp.background)
            flatten_bg = (r / 255.0, g / 255.0, b / 255.0)

        jobs: list[tuple[tl.ClipPlan, int, int, float, int]] = []
        for p in plans:
            width, height = compute_output_size(p.src_w, p.src_h, exp, fmt)
            fps = self._output_fps([p], exp)
            solo = dataclasses.replace(p, offset=0.0, layer_index=0)
            frames = 1 if single_frame else tl.finalize([solo], fps, legacy_single=True)
            if single_frame:
                solo.first_frame, solo.end_frame = 0, 1
            jobs.append((solo, width, height, fps, frames))
        total = sum(j[4] for j in jobs)
        done = 0
        errors: list[str] = []
        stem = safe_stem(exp.output_name)
        last_geometry = (0, 0, 0.0)
        for ordinal, (solo, width, height, fps, frames) in enumerate(jobs):
            run.check()
            if run.on_clip:
                run.on_clip(ordinal, len(jobs), solo.label)
            msg = f"Клип {ordinal + 1}/{len(jobs)}: {solo.label}"
            run.report(done, total, msg)
            out_path = unique_path(self.settings.outputs_dir, tl.clip_file_stem(stem, ordinal, solo), fmt.extension, exp.overwrite)
            chain = compiled.chains.get(solo.spec.id, []) + compiled.master
            composer = sink = None
            processed = 0
            try:
                composer = _Composer(
                    [solo], {solo.spec.id: chain}, [], width=width, height=height, fps=fps, ctx=run.ctx,
                    flatten_bg=flatten_bg, fit="contain", single_frame=single_frame, simple=True, hold_last=True,
                )
                audio_src = solo.path if (solo.has_audio and not solo.layer.muted and fmt.audio and exp.preserve_audio and not single_frame) else None
                if solo.has_audio and exp.preserve_audio and not fmt.audio and not single_frame and ordinal == 0:
                    run.warnings.append(f"Формат «{fmt.label}» не содержит звук — аудиодорожка не сохранена.")
                sink = open_sink(
                    fmt, exp, out_path, width, height, fps,
                    audio_src=audio_src, audio_start=solo.start, audio_duration=solo.duration if audio_src else None,
                )
                for fi in range(frames):
                    run.check()
                    sink.write(composer.frame(fi))
                    processed += 1
                    done += 1
                    if done % 3 == 0:
                        run.report(done, total, msg)
                files = sink.close()
                sink = None
                run.files_done.extend(files)
                last_geometry = (width, height, fps)
                run.warnings.extend(composer.warnings)
                run.clip_results.append(
                    ClipResult(
                        clip_id=solo.spec.id, name=solo.label, index=solo.index, success=True, output_path=str(files[0]),
                        frames_processed=processed, duration_sec=round(processed / fps, 3) if not single_frame else 0.0,
                        start_sec=round(plans[ordinal].offset, 4), width=width, height=height,
                    )
                )
            except PipelineCancelled:
                raise
            except (PipelineError, FfmpegError, RuntimeError, OSError, ValueError) as exc:
                done += frames - processed
                errors.append(f"Клип «{solo.label}»: {exc}")
                run.clip_results.append(
                    ClipResult(
                        clip_id=solo.spec.id, name=solo.label, index=solo.index, success=False, frames_processed=processed,
                        start_sec=round(plans[ordinal].offset, 4), errors=[str(exc)],
                    )
                )
            finally:
                if composer is not None:
                    composer.close()
                if sink is not None:
                    try:
                        sink.abort()
                    except Exception:
                        pass
        run.report(total, total, "Завершение записи…")
        files = run.files_done
        size = sum(f.stat().st_size for f in files if f.exists())
        ok = [c for c in run.clip_results if c.success]
        return PipelineResult(
            success=not errors and bool(files),
            output_path=str(files[0]) if files else None,
            files=[str(f) for f in files],
            errors=errors,
            warnings=run.warnings,
            passes_executed=compiled.passes_total,
            frames_processed=sum(c.frames_processed for c in ok),
            format=fmt.id,
            size_bytes=size,
            width=last_geometry[0],
            height=last_geometry[1],
            fps=last_geometry[2] if not single_frame else 0.0,
            duration_sec=round(sum(c.duration_sec for c in ok), 3),
            clips=run.clip_results,
        )

    # ------------------------------------------------------------------------ превью --
    def render_preview(
        self,
        spec: PipelineSpec,
        time_sec: float | None = None,
        max_dim: int = 1024,
        compare: bool = False,
        clip: str | int | None = None,
    ) -> tuple[bytes, dict[str, Any]]:
        """Один кадр результата в PNG (для MCP/REST). ``compare`` — «до | после» рядом.

        Классический конвейер: ``time_sec`` — позиция в источнике. Таймлайн: ``time_sec`` — позиция на таймлайне,
        кадр собирается из всех слоёв; с ``clip`` (id или порядковый номер) показывается только этот клип с его
        цепочкой, а ``time_sec`` отсчитывается от начала клипа.
        """
        if not spec.is_timeline:
            return self._render_preview_single(spec, time_sec, max_dim, compare)
        return self._render_preview_timeline(spec, time_sec, max_dim, compare, clip)

    def _render_preview_timeline(
        self, spec: PipelineSpec, time_sec: float | None, max_dim: int, compare: bool, clip: str | int | None
    ) -> tuple[bytes, dict[str, Any]]:
        warnings: list[str] = []
        compiled = self.build_chains(spec)
        if compiled.errors:
            raise PipelineError("; ".join(compiled.errors))
        plans = self.plan_timeline(spec, warnings, single_frame=True)
        if any(p.kind == "video" for p in plans) and not find_ffmpeg():
            raise PipelineError("FFmpeg не найден — он нужен для чтения видео.")
        exp = spec.export

        target: tl.ClipPlan | None = None
        if clip is not None:
            key = str(clip)
            target = next((p for p in plans if p.spec.id == key), None)
            if target is None and key.isdigit() and int(key) < len(plans):
                target = plans[int(key)]
            if target is None:
                raise PipelineError(f"Клип «{clip}» не найден среди отображаемых клипов таймлайна.")

        ref = target or min(plans, key=lambda p: (p.offset, p.layer_index))
        cap = self.settings.export.preview_max_dimension
        k = min(1.0, cap / max(ref.src_w, ref.src_h))
        width, height = max(16, round(ref.src_w * k)), max(16, round(ref.src_h * k))
        fps = self._output_fps([target] if target else plans, exp)
        black = (0.0, 0.0, 0.0)

        ctx = create_gl_context()
        composer: _Composer | None = None
        try:
            if target is not None:
                solo = dataclasses.replace(target, offset=0.0, layer_index=0)
                solo.first_frame, solo.end_frame = 0, max(1, tl.frame_edge(solo.duration, fps))
                local = min(max(0.0, float(time_sec or 0.0)), max(0.0, solo.duration - 1.0 / fps))
                fi = int(local * fps + 1e-6)
                chain = compiled.chains.get(solo.spec.id, []) + compiled.master
                composer = _Composer(
                    [solo], {solo.spec.id: chain}, [], width=width, height=height, fps=fps, ctx=ctx, flatten_bg=black,
                    fit="contain", single_frame=True, simple=True, hold_last=True,
                )
                timeline_t = target.offset + local
                used_passes = chain
            else:
                total_frames = tl.finalize(plans, fps)
                timeline_t = float(time_sec if time_sec is not None else (exp.frame_at_sec or 0.0))
                fi = min(total_frames - 1, max(0, int(timeline_t * fps + 1e-6)))
                composer = _Composer(
                    plans, compiled.chains, compiled.master, width=width, height=height, fps=fps, ctx=ctx, flatten_bg=black,
                    fit="contain", single_frame=True, simple=False, hold_last=True,
                )
                used_passes = [rp for p in tl.active_at(plans, fi) for rp in compiled.chains.get(p.spec.id, [])] + compiled.master
            result = composer.frame(fi)
            original = composer.raw_frame() if compare else None
            active_ids = [p.spec.id for p, _src in composer._active]
            composer_warnings = list(composer.warnings)
        finally:
            if composer is not None:
                composer.close()
            ctx.release()

        panel_scale = min(1.0, max_dim / max(width, height))
        pw, ph = max(1, round(width * panel_scale)), max(1, round(height * panel_scale))

        def _panel(arr: np.ndarray) -> Image.Image:
            im = Image.fromarray(arr, "RGBA").convert("RGB")
            return im.resize((pw, ph), Image.Resampling.LANCZOS) if (pw, ph) != (width, height) else im

        right = _panel(result)
        if original is not None:
            img = Image.new("RGB", (pw * 2 + 6, ph), (255, 255, 255))
            img.paste(_panel(original), (0, 0))
            img.paste(right, (pw + 6, 0))
        else:
            img = right
        buf = io.BytesIO()
        img.save(buf, "PNG", compress_level=4)
        meta = {
            "width": img.width,
            "height": img.height,
            "render_width": width,
            "render_height": height,
            "time_sec": timeline_t,
            "frame": fi,
            "input_kind": ref.kind,
            "passes": [p.label for p in used_passes],
            "clips": active_ids,
            "compare": compare,
            "timeline": True,
            "warnings": warnings + composer_warnings,
        }
        return buf.getvalue(), meta

    def _render_preview_single(
        self,
        spec: PipelineSpec,
        time_sec: float | None,
        max_dim: int,
        compare: bool,
    ) -> tuple[bytes, dict[str, Any]]:
        """Классический режим (один источник): кадр результата в PNG."""
        warnings: list[str] = []
        passes, _results, errors = self.build_render_passes(spec)
        if errors:
            raise PipelineError("; ".join(errors))
        kind, in_path, info = self.resolve_input(spec.input, warnings)
        if kind == "video" and not find_ffmpeg():
            raise PipelineError("FFmpeg не найден — он нужен для чтения видео.")

        cap = self.settings.export.preview_max_dimension
        if kind == "procedural":
            src_w, src_h = spec.input.width, spec.input.height
        else:
            assert info is not None
            src_w, src_h = info.width, info.height
        k = min(1.0, cap / max(src_w, src_h))
        width, height = max(16, round(src_w * k)), max(16, round(src_h * k))
        t = float(time_sec if time_sec is not None else spec.input.start_sec)

        if kind == "procedural":
            frame = testcard_rgba(width, height, spec.input.test_pattern)
        elif kind == "image":
            assert in_path is not None
            frame = resize_rgba(load_image_rgba(in_path), width, height)
        else:
            assert in_path is not None and info is not None
            frame = extract_frame(in_path, width, height, t, color_space=info.color_space, src_height=info.height)

        with OffscreenRenderer(width, height, passes, flatten_bg=(0.0, 0.0, 0.0)) as r:
            result = r.render(frame, t, int(t * (spec.input.fps or 30)))

        # Лимит max_dim действует на каждую панель отдельно (в режиме compare итоговая ширина ≈ 2×max_dim).
        panel_scale = min(1.0, max_dim / max(width, height))
        pw, ph = max(1, round(width * panel_scale)), max(1, round(height * panel_scale))

        def _panel(arr: np.ndarray) -> Image.Image:
            im = Image.fromarray(arr, "RGBA").convert("RGB")
            return im.resize((pw, ph), Image.Resampling.LANCZOS) if (pw, ph) != (width, height) else im

        right = _panel(result)
        if compare:
            left = _panel(frame)
            img = Image.new("RGB", (pw * 2 + 6, ph), (255, 255, 255))
            img.paste(left, (0, 0))
            img.paste(right, (pw + 6, 0))
        else:
            img = right
        buf = io.BytesIO()
        img.save(buf, "PNG", compress_level=4)
        meta = {
            "width": img.width,
            "height": img.height,
            "render_width": width,
            "render_height": height,
            "time_sec": t,
            "input_kind": kind,
            "passes": [p.label for p in passes],
            "compare": compare,
            "warnings": warnings,
        }
        return buf.getvalue(), meta

