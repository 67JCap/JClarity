"""Наложение слоёв таймлайна на CPU (numpy).

Кадры — ``uint8 RGBA`` с неумноженной («straight») альфой, строки сверху вниз, как их отдаёт ``OffscreenRenderer``.
Формулы — классическое Porter-Duff «over» с режимом смешивания по спецификации W3C Compositing:

    Cs' = (1 − αb)·Cs + αb·B(Cb, Cs)          # цвет слоя после смешивания с подложкой
    αo  = αs + αb·(1 − αs)                     # αs уже умножена на непрозрачность слоя
    Co  = (αs·Cs' + αb·(1 − αs)·Cb) / αo

Те же формулы реализует и браузерный композитор (``web/static/js/lib/gl.js``), поэтому предпросмотр и экспорт совпадают.

Быстрые пути: первый слой над пустотой и полностью непрозрачный слой в режиме «normal» возвращаются без вычислений —
самый частый случай (один видеослой) не стоит ни миллисекунды.
"""

from __future__ import annotations

import numpy as np

BLEND_MODES = ("normal", "add", "screen", "multiply")


def blank_frame(width: int, height: int) -> np.ndarray:
    """Пустой (прозрачный чёрный) кадр."""
    return np.zeros((int(height), int(width), 4), dtype=np.uint8)


def _blend(mode: str, cb: np.ndarray, cs: np.ndarray) -> np.ndarray:
    if mode == "add":
        return np.minimum(cb + cs, 1.0)
    if mode == "multiply":
        return cb * cs
    if mode == "screen":
        return cb + cs - cb * cs
    return cs


def composite(dst: np.ndarray | None, src: np.ndarray, opacity: float = 1.0, blend: str = "normal") -> np.ndarray:
    """Накладывает ``src`` на ``dst`` и возвращает новый кадр (или сам ``src``, если считать нечего).

    ``dst=None`` — над ``src`` ничего нет (первый слой).
    """
    if blend not in BLEND_MODES:
        raise ValueError(f"Неизвестный режим наложения «{blend}». Доступны: {', '.join(BLEND_MODES)}.")
    opacity = float(min(1.0, max(0.0, opacity)))
    if opacity <= 0.0:
        return dst if dst is not None else blank_frame(src.shape[1], src.shape[0])
    if dst is None:
        if opacity >= 1.0:
            return src
        out = src.copy()
        out[..., 3] = np.rint(out[..., 3].astype(np.float32) * opacity).astype(np.uint8)
        return out
    if blend == "normal" and opacity >= 1.0 and int(src[..., 3].min()) == 255:
        return src

    s = src.astype(np.float32) / 255.0
    d = dst.astype(np.float32) / 255.0
    cs, cb = s[..., :3], d[..., :3]
    sa = s[..., 3:4] * opacity
    da = d[..., 3:4]
    if blend != "normal":
        cs = (1.0 - da) * cs + da * _blend(blend, cb, cs)
    oa = sa + da * (1.0 - sa)
    num = sa * cs + da * (1.0 - sa) * cb
    rgb = np.where(oa > 1e-6, num / np.maximum(oa, 1e-6), 0.0)
    out = np.concatenate([rgb, oa], axis=-1)
    return np.rint(np.clip(out, 0.0, 1.0) * 255.0).astype(np.uint8)


def fit_contain(frame: np.ndarray, width: int, height: int) -> np.ndarray:
    """Вписывает кадр в ``width × height`` с сохранением пропорций; поля — непрозрачный чёрный."""
    fh, fw = frame.shape[:2]
    if (fw, fh) == (width, height):
        return frame
    from PIL import Image

    scale = min(width / fw, height / fh)
    nw, nh = max(1, round(fw * scale)), max(1, round(fh * scale))
    img = Image.fromarray(frame, "RGBA").resize((nw, nh), Image.LANCZOS)
    canvas = np.zeros((height, width, 4), dtype=np.uint8)
    canvas[..., 3] = 255
    x0, y0 = (width - nw) // 2, (height - nh) // 2
    canvas[y0 : y0 + nh, x0 : x0 + nw] = np.asarray(img)
    return canvas
