"""Pydantic-модели конвейера. JSON-представление ``PipelineSpec`` — основной контракт для UI, REST и ИИ-агентов."""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

from jclarity.compiler.models import ShaderLanguage
from jclarity.media.formats import ExportFormat

__all__ = [
    "BlendMode",
    "ClipResult",
    "ClipSpec",
    "ExportFormat",
    "ExportSpec",
    "InputKind",
    "LayerSpec",
    "MediaInput",
    "PipelineResult",
    "PipelineSpec",
    "ShaderPassSpec",
    "TimelineMode",
]


DEFAULT_LAYER_ID = "layer_1"


class InputKind(str, Enum):
    IMAGE = "image"
    VIDEO = "video"
    PROCEDURAL = "procedural"
    AUTO = "auto"  # определить по содержимому файла


class TimelineMode(str, Enum):
    """Как экспортировать несколько клипов таймлайна."""

    JOINED = "joined"      # все клипы подряд в одном файле
    SEPARATE = "separate"  # каждый клип — отдельный файл


class BlendMode(str, Enum):
    """Режим наложения слоя на то, что лежит под ним."""

    NORMAL = "normal"
    ADD = "add"
    SCREEN = "screen"
    MULTIPLY = "multiply"


class MediaInput(BaseModel):
    kind: InputKind = InputKind.PROCEDURAL
    path: str | None = Field(default=None, description="Путь к файлу (абсолютный, либо имя файла из workspace/uploads).")
    # Размер используется только для процедурной тест-карты; у файлов берётся собственный размер.
    width: int = Field(default=1280, ge=16, le=16384)
    height: int = Field(default=720, ge=16, le=16384)
    fps: float = Field(default=30.0, gt=0, le=240)
    duration_sec: float = Field(default=3.0, gt=0, le=3600, description="Длительность для статичных источников при экспорте в видео/анимацию.")
    start_sec: float = Field(default=0.0, ge=0, description="Начало диапазона (видео) / позиция кадра для экспорта в изображение. У фото и тест-карты — сдвиг времени u_time в шейдерах.")
    end_sec: float | None = Field(default=None, gt=0, description="Конец диапазона (видео). None — до конца.")
    test_pattern: str = Field(default="colorbars", description="Вариант тест-карты: colorbars | gradient | checker | alpha.")


class ShaderPassSpec(BaseModel):
    id: str = "pass_1"
    shader_name: str = Field(default="", description="Имя файла шейдера из папки shaders/ (например film_grade.slang).")
    enabled: bool = True
    params: dict[str, Any] = Field(default_factory=dict, description="Значения uniform-параметров; пропущенные берутся из @param default.")
    source: str | None = Field(default=None, description="Встроенный исходник шейдера (вместо shader_name) — для экспериментов без сохранения файла.")
    language: ShaderLanguage | None = Field(default=None, description="Язык встроенного исходника (slang | glsl).")

    @model_validator(mode="after")
    def _need_shader(self) -> "ShaderPassSpec":
        if not self.shader_name and not self.source:
            raise ValueError("Нужно указать shader_name или source.")
        return self


class ExportSpec(BaseModel):
    format: ExportFormat = ExportFormat.PNG
    output_name: str = "jclarity_render"
    fps: float | None = Field(default=None, gt=0, le=240, description="Кадровая частота результата. None — как у источника (видео) или 30.")
    preserve_audio: bool = True
    quality_crf: int = Field(default=18, ge=0, le=51, description="Качество видео (CRF): меньше — лучше. Для H.264/H.265/VP9.")
    quality: int = Field(default=90, ge=1, le=100, description="Качество JPEG/WebP (1–100).")
    preset: str = Field(default="medium", description="Скорость кодирования x264/x265: ultrafast … veryslow.")
    width: int | None = Field(default=None, ge=16, le=16384, description="Ширина результата. None — как у источника.")
    height: int | None = Field(default=None, ge=16, le=16384, description="Высота результата. None — как у источника.")
    scale: float = Field(default=1.0, gt=0, le=8, description="Множитель размера (если width/height не заданы).")
    duration_sec: float | None = Field(default=None, gt=0, le=3600, description="Длительность результата для статичных источников (переопределяет input.duration_sec).")
    loop: int = Field(default=0, ge=0, le=1000, description="Число повторов GIF/APNG/WebP (0 — бесконечно).")
    lossless: bool = False
    background: str = Field(default="#000000", description="Цвет подложки для форматов без прозрачности (#RRGGBB).")
    overwrite: bool = Field(default=False, description="Перезаписать файл с таким именем (иначе добавляется номер).")
    timeline_mode: TimelineMode = Field(
        default=TimelineMode.JOINED,
        description="Несколько клипов: 'joined' — все клипы подряд в одном файле, 'separate' — каждый клип в своём файле (имя + номер/имя клипа).",
    )
    frame_at_sec: float | None = Field(
        default=None, ge=0,
        description="Форматы-изображения при режиме 'joined': позиция кадра на таймлайне (с). None — начало. В режиме 'separate' берётся первый кадр каждого клипа.",
    )

    @field_validator("preset")
    @classmethod
    def _preset(cls, v: str) -> str:
        allowed = {"ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow"}
        return v if v in allowed else "medium"

    @field_validator("background")
    @classmethod
    def _bg(cls, v: str) -> str:
        v = v.strip()
        if len(v) == 7 and v.startswith("#"):
            try:
                int(v[1:], 16)
                return v
            except ValueError:
                pass
        return "#000000"


class LayerSpec(BaseModel):
    """Слой (дорожка) таймлайна. Слои накладываются снизу вверх: нижний — первый в списке ``PipelineSpec.layers``."""

    id: str = Field(default="layer_1", min_length=1, max_length=64, description="Уникальный идентификатор слоя.")
    name: str = Field(default="", description="Отображаемое имя слоя (V1, V2 …).")
    visible: bool = Field(default=True, description="Скрытый слой не попадает в результат (его клипы не экспортируются).")
    muted: bool = Field(default=False, description="Выключить звук клипов этого слоя (картинка остаётся).")
    opacity: float = Field(default=1.0, ge=0.0, le=1.0, description="Непрозрачность слоя при наложении (0–1).")
    blend: BlendMode = Field(default=BlendMode.NORMAL, description="Режим наложения: normal | add | screen | multiply.")
    locked: bool = Field(default=False, description="Только для редактора: запретить правку клипов слоя. На рендер не влияет.")


class ClipSpec(BaseModel):
    """Один клип таймлайна: диапазон источника (``input``), положение на слое и собственная цепочка шейдеров.

    На одном слое клипы не пересекаются; клипы разных слоёв, лежащие в одно и то же время, накладываются друг на друга.
    «Нарезка» — это разбиение клипа на два с общим источником и разными ``start_sec``/``end_sec``.
    """

    id: str = Field(default="clip_1", min_length=1, max_length=64, description="Уникальный идентификатор клипа внутри конвейера.")
    name: str = Field(default="", description="Отображаемое имя клипа (используется в имени файла при экспорте по отдельности).")
    enabled: bool = Field(default=True, description="Выключенный клип остаётся на таймлайне, но не попадает в экспорт.")
    layer: str | None = Field(default=None, description="id слоя. None — самый нижний слой.")
    offset_sec: float | None = Field(
        default=None, ge=0,
        description="Позиция начала клипа на таймлайне (с). None — сразу после предыдущего включённого клипа этого слоя (первый — с нуля).",
    )
    scale: float = Field(
        default=1.0, ge=0.05, le=10.0,
        description="Масштаб клипа в кадре (1.0 — вписать в холст; < 1 — уменьшить, > 1 — приблизить с обрезкой).",
    )
    x: float = Field(
        default=0.0, ge=-5.0, le=5.0,
        description="Смещение клипа по горизонтали в долях ширины холста (0 — по центру, + вправо).",
    )
    y: float = Field(
        default=0.0, ge=-5.0, le=5.0,
        description="Смещение клипа по вертикали в долях высоты холста (0 — по центру, + вниз).",
    )
    rotation: float = Field(
        default=0.0, ge=-360.0, le=360.0,
        description="Поворот клипа по часовой стрелке в градусах (0 — без поворота).",
    )
    input: MediaInput = Field(default_factory=MediaInput, description="Источник клипа и его диапазон (start_sec/end_sec для видео, duration_sec для фото и тест-карты).")
    passes: list[ShaderPassSpec] = Field(
        default_factory=list,
        description="Собственные проходы клипа: применяются только к нему, до наложения слоёв.",
    )


class PipelineSpec(BaseModel):
    """Конвейер обработки.

    * Классический вид: один источник ``input`` + ``passes`` (поля ``clips`` и ``layers`` пустые).
      ``passes`` — цепочка единственного клипа.
    * Таймлайн: ``clips`` по слоям ``layers``; ``input`` игнорируется. У каждого клипа свои ``passes``;
      ``PipelineSpec.passes`` — общие проходы: они применяются один раз к результату наложения всех слоёв.
    """

    name: str = "untitled_pipeline"
    description: str = ""
    input: MediaInput = Field(default_factory=MediaInput)
    passes: list[ShaderPassSpec] = Field(
        default_factory=list,
        description="Классический режим — проходы единственного клипа. Таймлайн — общие проходы поверх наложенных слоёв.",
    )
    layers: list[LayerSpec] = Field(default_factory=list, description="Слои снизу вверх. Пусто — один слой по умолчанию.")
    clips: list[ClipSpec] = Field(default_factory=list, description="Клипы таймлайна. Пусто — работает классический режим (input + passes).")
    export: ExportSpec = Field(default_factory=ExportSpec)

    @model_validator(mode="after")
    def _check_timeline(self) -> "PipelineSpec":
        seen: set[str] = set()
        for c in self.clips:
            if c.id in seen:
                raise ValueError(f"Повторяющийся id клипа «{c.id}»: идентификаторы клипов должны быть уникальны.")
            seen.add(c.id)
        layer_ids: set[str] = set()
        for ly in self.layers:
            if ly.id in layer_ids:
                raise ValueError(f"Повторяющийся id слоя «{ly.id}»: идентификаторы слоёв должны быть уникальны.")
            layer_ids.add(ly.id)
        for c in self.clips:
            if c.layer is None:
                continue
            if self.layers and c.layer not in layer_ids:
                raise ValueError(f"Клип «{c.id}» ссылается на неизвестный слой «{c.layer}». Известные слои: {', '.join(sorted(layer_ids))}.")
            if not self.layers and c.layer != DEFAULT_LAYER_ID:
                raise ValueError(f"Клип «{c.id}» ссылается на слой «{c.layer}», но слои не объявлены: добавьте их в PipelineSpec.layers.")
        return self

    @property
    def is_timeline(self) -> bool:
        return bool(self.clips)

    def timeline(self) -> list[ClipSpec]:
        """Клипы для обработки: у классического конвейера — один клип из ``input`` с цепочкой ``passes``."""
        if self.clips:
            return list(self.clips)
        return [ClipSpec(id="clip_1", name=self.name or "clip", input=self.input, passes=list(self.passes))]

    def layer_specs(self) -> list[LayerSpec]:
        """Слои снизу вверх (если не объявлены — один слой по умолчанию)."""
        return list(self.layers) if self.layers else [LayerSpec(id=DEFAULT_LAYER_ID, name="V1")]

    def master_passes(self) -> list[ShaderPassSpec]:
        """Общие проходы поверх композиции слоёв (в классическом режиме их нет: ``passes`` принадлежат клипу)."""
        return list(self.passes) if self.clips else []


class ClipResult(BaseModel):
    """Итог обработки одного клипа (в режиме 'separate' — отдельный файл, в 'joined' — участок общего файла)."""

    clip_id: str
    name: str = ""
    index: int = 0
    success: bool = True
    skipped: bool = False
    output_path: str | None = None
    frames_processed: int = 0
    duration_sec: float = 0.0
    start_sec: float = 0.0  # позиция клипа на таймлайне
    width: int = 0
    height: int = 0
    errors: list[str] = Field(default_factory=list)


class PipelineResult(BaseModel):
    success: bool
    output_path: str | None = None
    files: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    passes_executed: int = 0
    frames_processed: int = 0
    elapsed_sec: float = 0.0
    format: str = ""
    size_bytes: int = 0
    width: int = 0
    height: int = 0
    fps: float = 0.0
    duration_sec: float = 0.0
    cancelled: bool = False
    clips: list[ClipResult] = Field(default_factory=list, description="Итоги по каждому клипу (заполняется при обработке таймлайна).")
