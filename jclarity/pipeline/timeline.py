"""Таймлайн со слоями: план исполнения клипов и чистые функции «нарезки».

Модель
------
* Таймлайн состоит из **слоёв** (дорожек). Слои накладываются снизу вверх (первый в ``PipelineSpec.layers`` — нижний).
* На слое клипы лежат в произвольных позициях (``offset_sec``), с пропусками, но **не пересекаются**.
  Клипы разных слоёв, совпавшие по времени, накладываются: непрозрачность и режим слоя + альфа самих клипов.
* Длительность клипа — ``end_sec − start_sec`` для видео и ``duration_sec`` для фото / тест-карты.
* Нарезка — это разбиение клипа на два с общим источником и разными диапазонами.

Модуль не знает про GPU и ffmpeg: план строит ``PipelineEngine`` (он зондирует файлы), а здесь — арифметика и
преобразования описаний. Поэтому всё одинаково работает для UI, REST и MCP и легко тестируется.
"""

from __future__ import annotations

import copy
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jclarity.media.probe import MediaInfo
from jclarity.pipeline.models import ClipSpec, LayerSpec, MediaInput

MIN_CLIP_SEC = 0.04  # короче — не клип (меньше одного кадра при 24+ к/с)
EPS = 1e-6


# ------------------------------------------------------------------------------------------- план --
@dataclass
class ClipPlan:
    """Разрешённый клип: источник найден и измерен, положение и длительность известны."""

    index: int                     # порядковый номер среди включённых клипов (для имён файлов и прогресса)
    spec: ClipSpec
    layer_index: int               # номер слоя снизу (0 — нижний)
    layer: LayerSpec
    kind: str                      # procedural | image | video
    path: Path | None
    info: MediaInfo | None
    src_w: int
    src_h: int
    start: float                   # точка входа в источнике (с); у фото и тест-карты — сдвиг времени u_time
    duration: float                # длительность на таймлайне (с)
    offset: float = 0.0            # позиция клипа на таймлайне (с)
    first_frame: int = 0           # первый кадр клипа в общем результате
    end_frame: int = 0             # кадр после последнего (диапазон [first_frame, end_frame))

    @property
    def label(self) -> str:
        return self.spec.name or self.spec.id

    @property
    def end(self) -> float:
        return self.offset + self.duration

    @property
    def frames(self) -> int:
        return max(0, self.end_frame - self.first_frame)

    @property
    def has_audio(self) -> bool:
        return self.kind == "video" and bool(self.info and self.info.has_audio)

    @property
    def source_fps(self) -> float:
        if self.kind == "video" and self.info and self.info.fps:
            return float(self.info.fps)
        return float(self.spec.input.fps or 30.0)


def video_range(inp: MediaInput, total_duration: float) -> tuple[float, float]:
    """Диапазон видео-клипа ``(start, duration)`` с учётом длительности файла."""
    start = float(inp.start_sec or 0.0)
    if inp.end_sec and total_duration:
        end = min(float(inp.end_sec), total_duration)
    else:
        end = float(inp.end_sec or total_duration or 0.0)
    return start, max(0.0, end - start)


def frame_edge(seconds: float, fps: float) -> int:
    """Номер кадра на границе ``seconds``. ``ceil`` с допуском — как у одиночного видео-клипа."""
    return math.ceil(seconds * fps - EPS)


def resolve_offsets(entries: list[tuple[ClipSpec, int, float]]) -> list[float]:
    """Позиции клипов на таймлайне.

    ``entries`` — ``(клип, номер слоя, длительность)`` в порядке списка. Явный ``offset_sec`` берётся как есть;
    ``None`` — сразу после предыдущего клипа этого слоя (первый — с нуля).
    """
    cursor: dict[int, float] = {}
    out: list[float] = []
    for clip, layer_idx, dur in entries:
        off = clip.offset_sec if clip.offset_sec is not None else cursor.get(layer_idx, 0.0)
        out.append(float(off))
        cursor[layer_idx] = float(off) + dur
    return out


def find_overlaps(plans: list[ClipPlan]) -> list[str]:
    """Сообщения о пересечениях клипов внутри одного слоя (на разных слоях пересечение — норма)."""
    problems: list[str] = []
    by_layer: dict[int, list[ClipPlan]] = {}
    for p in plans:
        by_layer.setdefault(p.layer_index, []).append(p)
    for items in by_layer.values():
        items = sorted(items, key=lambda c: c.offset)
        for a, b in zip(items, items[1:]):
            if a.end > b.offset + 1e-4:
                name = a.layer.name or a.layer.id
                problems.append(
                    f"Клипы «{a.label}» и «{b.label}» пересекаются на слое «{name}»: "
                    f"первый заканчивается на {a.end:.3f} с, второй начинается на {b.offset:.3f} с. "
                    "Сдвиньте один из них или переложите на другой слой."
                )
    return problems


def finalize(plans: list[ClipPlan], fps: float, *, legacy_single: bool = False) -> int:
    """Проставляет каждому клипу диапазон кадров и возвращает общее число кадров таймлайна (≥ 1).

    Границы считаются от начала таймлайна (``edge(offset + duration)``), поэтому ошибки округления не накапливаются
    и звук не «уезжает» от картинки. ``legacy_single`` сохраняет формулы одиночного клипа версии 0.2:
    видео — ``ceil``, фото — ``round``.
    """
    if legacy_single and len(plans) == 1 and plans[0].offset == 0.0:
        p = plans[0]
        p.first_frame = 0
        p.end_frame = max(1, frame_edge(p.duration, fps) if p.kind == "video" else round(p.duration * fps))
        return p.end_frame
    total = 0
    for p in plans:
        p.first_frame = frame_edge(p.offset, fps)
        p.end_frame = max(p.first_frame + 1, frame_edge(p.offset + p.duration, fps)) if p.duration > 0 else p.first_frame
        total = max(total, p.end_frame)
    return max(1, total)


def timeline_duration(plans: list[ClipPlan]) -> float:
    return max((p.end for p in plans), default=0.0)


def active_at(plans: list[ClipPlan], frame: int) -> list[ClipPlan]:
    """Клипы, видимые на кадре ``frame``: снизу вверх (порядок наложения)."""
    return sorted((p for p in plans if p.first_frame <= frame < p.end_frame), key=lambda p: (p.layer_index, p.offset))


def locate(plans: list[ClipPlan], t: float, layer_index: int | None = None) -> tuple[ClipPlan, float] | None:
    """Верхний клип под позицией ``t`` (или конкретного слоя) и локальное время внутри него."""
    best: ClipPlan | None = None
    for p in plans:
        if layer_index is not None and p.layer_index != layer_index:
            continue
        if p.offset - EPS <= t < p.end - EPS and (best is None or p.layer_index > best.layer_index):
            best = p
    if best is None:
        return None
    return best, max(0.0, t - best.offset)


def describe(plans: list[ClipPlan]) -> list[dict[str, Any]]:
    """Сводка по клипам для UI/REST/ИИ: где клип лежит и какой у него диапазон."""
    out: list[dict[str, Any]] = []
    for p in plans:
        out.append(
            {
                "index": p.index,
                "id": p.spec.id,
                "name": p.label,
                "layer": p.layer.id,
                "layer_index": p.layer_index,
                "kind": p.kind,
                "path": str(p.path) if p.path else None,
                "offset_sec": round(p.offset, 4),
                "duration_sec": round(p.duration, 4),
                "end_sec": round(p.end, 4),
                "source_start_sec": round(p.start, 4),
                "source_end_sec": round(p.start + p.duration, 4) if p.kind == "video" else None,
                "width": p.src_w,
                "height": p.src_h,
                "fps": round(p.source_fps, 3),
                "has_audio": p.has_audio,
                "passes": [q.shader_name or q.id for q in p.spec.passes],
            }
        )
    return out


# --------------------------------------------------------------------------------------- нарезка --
_SUFFIX = re.compile(r"_(\d+)$")


def unique_id(existing: set[str], base: str) -> str:
    """Свободный идентификатор вида ``base_2``, ``base_3`` …"""
    base = _SUFFIX.sub("", base) or "clip"
    n = 2
    while f"{base}_{n}" in existing:
        n += 1
    return f"{base}_{n}"


def split_clip(clip: ClipSpec, local_sec: float, *, kind: str, duration: float, new_id: str, offset: float) -> tuple[ClipSpec, ClipSpec]:
    """Разрезает клип на два в точке ``local_sec`` (секунды от начала клипа).

    * видео: общий источник, ``A = [start, start+local]``, ``B = [start+local, end]``;
    * фото / тест-карта: длительности ``local`` и ``duration − local``, а у второй половины ``start_sec`` сдвигается на
      ``local`` — тогда время ``u_time`` в шейдерах не прыгает на границе нарезки.

    Обе половины получают явные позиции на слое и независимые копии цепочки шейдеров.
    """
    if not (MIN_CLIP_SEC <= local_sec <= duration - MIN_CLIP_SEC):
        raise ValueError(
            f"Нельзя резать так близко к краю клипа: точка {local_sec:.3f} с при длительности {duration:.3f} с "
            f"(минимальный остаток — {MIN_CLIP_SEC} с)."
        )
    a, b = copy.deepcopy(clip), copy.deepcopy(clip)
    b.id = new_id
    a.offset_sec = round(offset, 6)
    b.offset_sec = round(offset + local_sec, 6)
    if kind == "video":
        cut = float(clip.input.start_sec or 0.0) + local_sec
        a.input.end_sec = round(cut, 6)
        b.input.start_sec = round(cut, 6)
    else:
        a.input.duration_sec = round(local_sec, 6)
        b.input.duration_sec = round(duration - local_sec, 6)
        b.input.start_sec = round(float(clip.input.start_sec or 0.0) + local_sec, 6)
    return a, b


def clip_file_stem(stem: str, ordinal: int, plan: ClipPlan, width: int = 2) -> str:
    """Имя файла клипа при раздельном экспорте: ``<имя>_<NN>_<клип>`` (имя клипа очищается от лишнего)."""
    label = re.sub(r"[^\w\-]+", "_", plan.label, flags=re.UNICODE).strip("_")[:40]
    return f"{stem}_{ordinal + 1:0{width}d}" + (f"_{label}" if label and label.lower() != stem.lower() else "")
