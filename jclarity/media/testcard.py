"""Генератор тестовых картинок — единый источник «тест-карты» для браузера и сервера.

Картинка нарисована так, чтобы по ней сразу было видно ориентацию (метки TOP-LEFT / BOTTOM-RIGHT),
цветопередачу (SMPTE-полосы, градиенты), резкость (шахматка, окружности) и прозрачность.
"""

from __future__ import annotations

import io
import math

import numpy as np
from PIL import Image, ImageDraw, ImageFont

VARIANTS = ("colorbars", "gradient", "checker", "alpha")


def _font(size: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    try:
        return ImageFont.load_default(size=max(8, size))
    except Exception:  # pragma: no cover - очень старый Pillow
        return ImageFont.load_default()


def _colorbars(w: int, h: int) -> Image.Image:
    img = Image.new("RGBA", (w, h), (18, 22, 30, 255))
    d = ImageDraw.Draw(img)

    bars = [(235, 235, 235), (235, 235, 16), (16, 235, 235), (16, 235, 16), (235, 16, 235), (235, 16, 16), (16, 16, 235)]
    top_h = int(h * 0.56)
    bw = w / len(bars)
    for i, c in enumerate(bars):
        d.rectangle([round(i * bw), 0, round((i + 1) * bw) - 1, top_h], fill=c + (255,))

    # Серая шкала
    y0, y1 = top_h + 1, top_h + int(h * 0.09)
    arr = np.linspace(0, 255, w, dtype=np.uint8)
    ramp = np.zeros((y1 - y0 + 1, w, 4), dtype=np.uint8)
    ramp[..., 0] = ramp[..., 1] = ramp[..., 2] = arr[None, :]
    ramp[..., 3] = 255
    img.paste(Image.fromarray(ramp, "RGBA"), (0, y0))

    # Цветовой круг (оттенок по X, насыщенность падает вниз)
    y2, y3 = y1 + 1, y1 + int(h * 0.09)
    hh = max(1, y3 - y2 + 1)
    xs = np.linspace(0, 1, w)[None, :].repeat(hh, 0)
    ys = np.linspace(1, 0.15, hh)[:, None].repeat(w, 1)
    hue = xs * 6.0
    # HSV → RGB (V = 1, насыщенность падает сверху вниз)
    i = np.floor(hue).astype(int) % 6
    fr = hue - np.floor(hue)
    p_, q_, t_ = 1 - ys, 1 - fr * ys, 1 - (1 - fr) * ys
    R = np.choose(i, [np.ones_like(ys), q_, p_, p_, t_, np.ones_like(ys)])
    G = np.choose(i, [t_, np.ones_like(ys), np.ones_like(ys), q_, p_, p_])
    B = np.choose(i, [p_, p_, t_, np.ones_like(ys), np.ones_like(ys), q_])
    hue_img = np.stack([R, G, B, np.ones_like(R)], axis=-1)
    img.paste(Image.fromarray((hue_img * 255).astype(np.uint8), "RGBA"), (0, y2))

    # Нижняя часть: шахматка | окружности | диагонали + надпись
    by0 = y3 + 2
    zone_h = h - by0
    third = w // 3
    cell = max(8, zone_h // 8)
    for ix in range(0, third, cell):
        for iy in range(by0, h, cell):
            if ((ix // cell) + ((iy - by0) // cell)) % 2 == 0:
                d.rectangle([ix, iy, min(ix + cell, third) - 1, min(iy + cell, h) - 1], fill=(235, 235, 235, 255))
    cx, cy = third + third // 2, by0 + zone_h // 2
    rmax = min(third // 2, zone_h // 2) - 2
    for n in range(1, 6):
        rad = rmax * n / 5
        d.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], outline=(255, 255, 255, 255), width=max(1, cell // 6))
    d.line([cx - rmax, cy, cx + rmax, cy], fill=(255, 80, 80, 255), width=max(1, cell // 8))
    d.line([cx, cy - rmax, cx, cy + rmax], fill=(80, 255, 80, 255), width=max(1, cell // 8))
    x_start = 2 * third
    step = max(6, cell // 2)
    for off in range(-zone_h, third + zone_h, step):
        d.line([x_start + off, h, x_start + off + zone_h, by0], fill=(200, 160, 40, 255), width=max(1, step // 4))
    d.text((x_start + 10, by0 + 6), "JClarity", fill=(255, 255, 255, 255), font=_font(max(14, zone_h // 3)))

    # Метки ориентации
    fs = max(12, h // 28)
    d.rectangle([0, 0, int(fs * 8.6), int(fs * 1.5)], fill=(0, 0, 0, 200))
    d.text((6, 3), "TOP-LEFT  ^", fill=(255, 255, 255, 255), font=_font(fs))
    label = "BOTTOM-RIGHT  v"
    tw = d.textlength(label, font=_font(fs))
    d.rectangle([w - tw - 14, h - int(fs * 1.5) - 2, w, h], fill=(0, 0, 0, 200))
    d.text((w - tw - 8, h - int(fs * 1.5)), label, fill=(255, 255, 255, 255), font=_font(fs))
    d.rectangle([0, 0, w - 1, h - 1], outline=(255, 255, 255, 255), width=1)
    return img


def _gradient(w: int, h: int) -> Image.Image:
    x = np.linspace(0, 1, w, dtype=np.float32)[None, :].repeat(h, 0)
    y = np.linspace(1, 0, h, dtype=np.float32)[:, None].repeat(w, 1)  # верх = 1 (как v_uv.y)
    arr = np.stack([x, y, np.full_like(x, 0.5), np.ones_like(x)], axis=-1)
    return Image.fromarray((arr * 255).astype(np.uint8), "RGBA")


def _checker(w: int, h: int) -> Image.Image:
    cell = max(8, min(w, h) // 20)
    yy, xx = np.mgrid[0:h, 0:w]
    v = (((xx // cell) + (yy // cell)) % 2) * 205 + 25
    arr = np.stack([v, v, v, np.full_like(v, 255)], axis=-1).astype(np.uint8)
    return Image.fromarray(arr, "RGBA")


def _alpha(w: int, h: int) -> Image.Image:
    """Цветные фигуры с градиентом прозрачности на полностью прозрачном фоне."""
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    cx, cy = w / 2, h / 2
    dist = np.sqrt(((xx - cx) / (w * 0.32)) ** 2 + ((yy - cy) / (h * 0.42)) ** 2)
    alpha = np.clip(1.0 - dist, 0, 1)
    ang = (np.arctan2(yy - cy, xx - cx) / (2 * math.pi)) % 1.0
    rgb = np.stack(
        [0.5 + 0.5 * np.cos(2 * math.pi * (ang + o)) for o in (0.0, 0.33, 0.67)], axis=-1
    )
    arr = np.concatenate([rgb, alpha[..., None]], axis=-1)
    layer = Image.fromarray((arr * 255).astype(np.uint8), "RGBA")
    img.alpha_composite(layer)
    d = ImageDraw.Draw(img)
    d.rectangle([w // 16, h // 16, w // 16 + w // 8, h // 16 + h // 8], fill=(255, 255, 255, 128))
    d.text((w // 16 + 4, h // 16 + 4), "a=0.5", fill=(0, 0, 0, 255), font=_font(max(12, h // 30)))
    return img


def make_testcard(width: int = 1280, height: int = 720, variant: str = "colorbars") -> Image.Image:
    width, height = max(16, int(width)), max(16, int(height))
    if variant == "gradient":
        return _gradient(width, height)
    if variant == "checker":
        return _checker(width, height)
    if variant == "alpha":
        return _alpha(width, height)
    return _colorbars(width, height)


def testcard_rgba(width: int, height: int, variant: str = "colorbars") -> np.ndarray:
    """Тест-карта как массив (H, W, 4) uint8, строки сверху вниз."""
    return np.asarray(make_testcard(width, height, variant), dtype=np.uint8).copy()


def testcard_png(width: int = 1280, height: int = 720, variant: str = "colorbars") -> bytes:
    buf = io.BytesIO()
    make_testcard(width, height, variant).save(buf, "PNG", compress_level=3)
    return buf.getvalue()
