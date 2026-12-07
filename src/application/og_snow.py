"""Снежинки и марка Glide на шеринговых PNG.

Рисуем без сети и без шрифтовых глифов-снежинок: шесть лучей линиями, набор позиций
детерминированный — кэш PNG не прыгает от рендера к рендеру.
"""

from __future__ import annotations

import io
import math
from collections.abc import Sequence
from typing import Any

from PIL import Image, ImageDraw

Box = tuple[int, int, int, int]
_SNOW = (255, 255, 255)


def overlay_snowflakes(
    img: Image.Image,
    *,
    seed: int = 11,
    count: int = 42,
    exclude: Sequence[Box] = (),
) -> None:
    """Полупрозрачные снежинки поверх уже нарисованной картинки."""
    w, h = img.size
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    rng = _Lcg(seed)
    placed = 0
    attempts = 0
    while placed < count and attempts < count * 12:
        attempts += 1
        x = rng.randrange(12, max(13, w - 12))
        y = rng.randrange(12, max(13, h - 12))
        size = 4 + rng.randrange(0, 11)
        if any(x0 - 6 <= x <= x1 + 6 and y0 - 6 <= y <= y1 + 6 for x0, y0, x1, y1 in exclude):
            continue
        alpha = 55 + rng.randrange(0, 90)
        _flake(draw, x, y, size, (*_SNOW, alpha))
        placed += 1
    img.paste(Image.alpha_composite(img.convert("RGBA"), layer).convert(img.mode))


def paste_cover(
    img: Image.Image,
    cover: bytes | None,
    box: Box,
    *,
    focus: tuple[float, float] = (0.5, 0.38),
) -> bool:
    """Вписать фото в прямоугольник (cover-crop). Нет байтов или битый файл — False."""
    x0, y0, x1, y1 = box
    bw, bh = x1 - x0, y1 - y0
    if bw <= 0 or bh <= 0 or not cover:
        return False
    try:
        src = Image.open(io.BytesIO(cover)).convert("RGB")
    except Exception:
        return False
    sw, sh = src.size
    if sw < 2 or sh < 2:
        return False
    scale = max(bw / sw, bh / sh)
    nw, nh = max(bw, int(sw * scale + 0.5)), max(bh, int(sh * scale + 0.5))
    src = src.resize((nw, nh), Image.Resampling.LANCZOS)
    cx = int(nw * focus[0] - bw / 2)
    cy = int(nh * focus[1] - bh / 2)
    cx = max(0, min(cx, nw - bw))
    cy = max(0, min(cy, nh - bh))
    img.paste(src.crop((cx, cy, cx + bw, cy + bh)), (x0, y0))
    return True


def fade_edge(img: Image.Image, box: Box, *, side: str, width: int, color: tuple[int, int, int]) -> None:
    """Мягкий переход фото в текстовую панель."""
    x0, y0, x1, y1 = box
    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    steps = max(1, width)
    for i in range(steps):
        t = i / steps
        alpha = int(220 * (t**1.4))
        fill = (*color, alpha)
        if side == "right":
            x = x1 - steps + i
            draw.line([(x, y0), (x, y1)], fill=fill)
        elif side == "bottom":
            y = y1 - steps + i
            draw.line([(x0, y), (x1, y)], fill=fill)
    img.paste(Image.alpha_composite(img.convert("RGBA"), overlay).convert(img.mode))


def draw_glide_mark(
    draw: ImageDraw.ImageDraw,
    *,
    right: int,
    y: int,
    size: int = 36,
    accent: tuple[int, int, int] = (94, 214, 210),
    ink: tuple[int, int, int] = (8, 28, 32),
) -> int:
    """Бирюзовый чип «Glide» — правый край ``right``, верх ``y``. Возвращает ширину."""
    from src.application.ice_city_day_og import _font

    font = _font("Inter-Bold.ttf", size)
    label = "Glide"
    pad_x, pad_y = 18, 8
    tw = int(draw.textlength(label, font=font))
    box_w = tw + pad_x * 2
    box_h = size + pad_y * 2
    x = right - box_w
    draw.rounded_rectangle([(x, y), (x + box_w, y + box_h)], radius=box_h // 2, fill=accent)
    draw.text((x + pad_x, y + pad_y - 2), label, font=font, fill=ink)
    return box_w


class _Lcg:
    def __init__(self, seed: int) -> None:
        self._n = seed & 0xFFFFFFFF

    def randrange(self, start: int, stop: int) -> int:
        self._n = (1664525 * self._n + 1013904223) & 0xFFFFFFFF
        span = max(1, stop - start)
        return start + (self._n % span)


def _flake(draw: ImageDraw.ImageDraw, cx: int, cy: int, size: int, fill: Any) -> None:
    width = max(1, size // 7)
    for deg in (0, 60, 120):
        rad = math.radians(deg)
        dx = size * math.cos(rad)
        dy = size * math.sin(rad)
        draw.line([(cx - dx, cy - dy), (cx + dx, cy + dy)], fill=fill, width=width)
    hub = max(1, size // 5)
    draw.ellipse([(cx - hub, cy - hub), (cx + hub, cy + hub)], fill=fill)
