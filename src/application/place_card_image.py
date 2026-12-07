"""
Картинка места для шеринга: og.png (1200×630) и story.png (1080×1920) — TASK-146.

Единственное место продукта с тёмной, драматичной подачей (DEC-007): это не часть
интерфейса, а экспортируемый артефакт для чужой ленты. В чате его сначала видят,
потом читают, поэтому на картинке — план, а не реклама: что, когда, почём, где.
Приглашение «Погнали кататься?» — цельная карточка: фото слева на og и сверху
на сторис, текст справа или снизу. Байты фото передаёт вызывающий код, рендер
в сеть не ходит. Остальные картинки места по-прежнему без фото.

Всё, что на картинке, берётся из той же модели, что и страница (``place_page``):
ни одной декоративной цифры.
"""

from __future__ import annotations

import io
from datetime import date, datetime
from typing import Any, Mapping
from urllib.parse import urlparse

from PIL import Image, ImageDraw, ImageFont

from src.application.ice_city_day_og import _font
from src.application.og_snow import fade_edge, paste_cover
from src.shared.venue_types import has_public_skating
from src.application.ice_city_day import plural_ru
from src.application.place_page import (
    _WEEKDAYS_SHORT,
    _parse_iso_date,
    _services,
    _where,
    absolute_day_label,
    session_kind_label,
    slot_price,
    slot_price_lines,
    slot_when,
    status_badge,
)

OG_SIZE = (1200, 630)
STORY_SIZE = (1080, 1920)

_TOP = (11, 74, 80)
_BOTTOM = (4, 12, 18)
_INK = (255, 255, 255)
_MUTED = (160, 190, 200)
_ACCENT = (94, 214, 210)
_LINE = (40, 70, 80)

_STORY_QR_SIZE = 200


def share_display_path(page_url: str) -> str:
    """Короткий путь для корешка story.png — без хоста (TASK-168)."""
    u = urlparse((page_url or "").strip())
    path = u.path or "/"
    if u.query:
        path = f"{path}?{u.query}"
    return path


def _story_qr_image(share_url: str, size: int) -> Image.Image | None:
    url = (share_url or "").strip()
    if not url:
        return None
    try:
        import qrcode
    except ImportError:
        return None
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=3,
        border=1,
    )
    qr.add_data(url)
    qr.make(fit=True)
    raw = qr.make_image(fill_color="black", back_color="white")
    pil = raw.get_image() if hasattr(raw, "get_image") else raw
    if not isinstance(pil, Image.Image):
        return None
    return pil.convert("RGB").resize((size, size), Image.Resampling.LANCZOS)


def _gradient(size: tuple[int, int]) -> Image.Image:
    w, h = size
    img = Image.new("RGB", size, _BOTTOM)
    draw = ImageDraw.Draw(img)
    for y in range(h):
        t = (y / max(1, h - 1)) ** 0.8
        color = tuple(int(_TOP[i] + (_BOTTOM[i] - _TOP[i]) * t) for i in range(3))
        draw.line([(0, y), (w, y)], fill=color)
    return img


def _wrap(draw: ImageDraw.ImageDraw, text: str, font: Any, max_w: int, max_lines: int) -> list[str]:
    words = (text or "").split()
    lines: list[str] = []
    current = ""
    for word in words:
        trial = f"{current} {word}".strip()
        if draw.textlength(trial, font=font) <= max_w:
            current = trial
            continue
        if current:
            lines.append(current)
        current = word
        if len(lines) == max_lines:
            break
    if current and len(lines) < max_lines:
        lines.append(current)
    if len(lines) == max_lines and " ".join(lines) != " ".join(words):
        last = lines[-1]
        while last and draw.textlength(last + "…", font=font) > max_w:
            last = last[:-1]
        lines[-1] = last.rstrip() + "…"
    # Одно слово длиннее строки — режем по ширине.
    out = []
    for line in lines:
        while line and draw.textlength(line, font=font) > max_w:
            line = line[:-2] + "…"
        out.append(line)
    return out


_TYPE_COLORS = {
    "ice": (42, 167, 201),
    "outdoor": (42, 167, 201),
    "gym": (224, 138, 30),
    "choreo": (224, 138, 30),
    "shop": (122, 90, 245),
}


def card_lines(view: Mapping[str, Any], *, invite: bool) -> dict[str, str]:
    """Тексты картинки — отдельно от рисования, чтобы их можно было проверить тестом.

    Даты только абсолютные («Пт, 2 окт»): превью живёт в кэше Telegram днями.
    """
    card = view["card"]
    city = str(card.get("city_name") or "").strip()
    vt = card.get("venue_type")
    skating = has_public_skating(vt)
    kicker = "Погнали кататься?" if invite and skating else ("Погнали?" if invite else "Карта льда")
    if city and not invite:
        kicker = f"{kicker} · {city}"
    slot = view.get("focus") or (view.get("next_slot") if skating else None)
    big = ""
    day = ""
    time = ""
    sub_bits: list[str] = []
    if slot is not None:
        big = slot_when(slot, today=view["today"], absolute=True)
        d = _parse_iso_date(slot.get("local_date"))
        day = absolute_day_label(d) if d else ""
        time = str(slot.get("starts_at_local") or "")[:5]
        price = slot_price(slot)
        if price:
            sub_bits.append(price)
    elif vt == "shop":
        big = " · ".join(_services(card)) or "Магазин для катания"
    else:
        badge = status_badge(view)
        if badge and badge[0] in ("closed", "open", "shut"):
            big = badge[1]
        elif skating and view.get("session_count"):
            n = int(view["session_count"])
            big = f"{n} {plural_ru(n, 'сеанс', 'сеанса', 'сеансов')} на неделе"
        else:
            big = str(card.get("venue_noun") or "")
    district = str(card.get("district") or "").strip()
    if district:
        sub_bits.append(district)
    elif _where(card):
        sub_bits.append(_where(card))
    kind_line = session_kind_label(slot) if slot is not None else ""
    return {
        "kicker": kicker.upper(),
        "title": str(card.get("name") or ""),
        "kind": kind_line,
        "big": big,
        "day": day,
        "time": time,
        "sub": " · ".join(sub_bits),
        # Детский билет и прокат — то, что спрашивают первым, когда зовут с ребёнком.
        "extra": " · ".join(
            line for line in (slot_price_lines(slot) if slot is not None else []) if not line.startswith("Взрослый")
        ),
        "foot": "Расписание, цены и как добраться — по ссылке",
    }


def _corner_cut(draw: ImageDraw.ImageDraw, size: tuple[int, int], cut: int) -> None:
    """Срез 45° в правом верхнем углу — «ribbon»-геометрия продукта (mini-app-arena-ribbon.css)."""
    w, _h = size
    draw.polygon([(w - cut, 0), (w, 0), (w, cut)], fill=_ACCENT)


def _render_og(view: Mapping[str, Any], lines: Mapping[str, str]) -> Image.Image:
    w, h = OG_SIZE
    img = _gradient(OG_SIZE)
    draw = ImageDraw.Draw(img)
    _corner_cut(draw, OG_SIZE, 64)
    pad = 80
    inner = w - pad * 2
    rail = _TYPE_COLORS.get(str(view["card"].get("venue_type")), _MUTED)
    f_kicker = _font("Inter-SemiBold.ttf", 30)
    f_title = _font("Inter-Bold.ttf", 72)
    f_big = _font("Inter-Bold.ttf", 64)
    f_sub = _font("Inter-Regular.ttf", 34)
    f_foot = _font("Inter-Regular.ttf", 28)

    y = 72
    draw.text((pad, y), lines["kicker"], font=f_kicker, fill=_ACCENT)
    y += 58
    top_of_rail = y + 8
    for line in _wrap(draw, lines["title"], f_title, inner, 2):
        draw.text((pad, y), line, font=f_title, fill=_INK)
        y += 84
    y += 18
    if lines.get("kind"):
        f_kind = _font("Inter-SemiBold.ttf", 36)
        for line in _wrap(draw, lines["kind"], f_kind, inner, 2):
            draw.text((pad, y), line, font=f_kind, fill=_MUTED)
            y += 48
        y += 8
    for line in _wrap(draw, lines["big"], f_big, inner, 2):
        draw.text((pad, y), line, font=f_big, fill=_ACCENT)
        y += 76
    if lines["sub"]:
        y += 4
        for line in _wrap(draw, lines["sub"], f_sub, inner, 1):
            draw.text((pad, y), line, font=f_sub, fill=_MUTED)
            y += 44
    # Цветная рейка типа места — та же, что у строки в каталоге (DEC-006).
    draw.rectangle([(pad - 32, top_of_rail), (pad - 26, y - 6)], fill=rail)

    foot_y = h - 96
    draw.line([(pad, foot_y - 28), (w - pad, foot_y - 28)], fill=_LINE, width=2)
    brand = "Glide"
    brand_w = int(draw.textlength(brand, font=f_foot))
    foot = _wrap(draw, lines["foot"], f_foot, inner - brand_w - 40, 1)
    if foot:
        draw.text((pad, foot_y), foot[0], font=f_foot, fill=_MUTED)
    draw.text((w - pad - brand_w, foot_y), brand, font=f_foot, fill=_ACCENT)
    return img


def _render_story(
    view: Mapping[str, Any],
    lines: Mapping[str, str],
    *,
    share_url: str = "",
    display_path: str = "",
) -> Image.Image:
    """
    Сторис — постер-билет. В историях URL в пикселях не кликается — только QR на share_url
    и крупный бренд GLIDE на корешке; ссылку человек кладёт в чат/стикер отдельно.
    """
    w, h = STORY_SIZE
    img = _gradient(STORY_SIZE)
    draw = ImageDraw.Draw(img)
    pad = 84
    f_kicker = _font("Inter-SemiBold.ttf", 40)
    f_title = _font("Inter-Bold.ttf", 76)
    f_day = _font("Inter-SemiBold.ttf", 52)
    f_time = _font("Inter-Bold.ttf", 210)
    f_big = _font("Inter-Bold.ttf", 76)
    f_sub = _font("Inter-Regular.ttf", 42)
    f_brand_lg = _font("Inter-Bold.ttf", 88)
    f_brand_tag = _font("Inter-SemiBold.ttf", 40)
    f_brand_hint = _font("Inter-Regular.ttf", 34)

    draw.text((pad, 220), lines["kicker"], font=f_kicker, fill=_ACCENT)

    # Билет: тёмная плашка с вырезами-полукругами на линии отрыва.
    left, right = pad - 20, w - pad + 20
    top, bottom = 330, 1560
    stub_y = 1300
    ticket = (13, 32, 40)
    draw.rounded_rectangle([(left, top), (right, bottom)], radius=36, fill=ticket, outline=_LINE, width=2)
    notch = 34
    for cx in (left, right):
        draw.ellipse([(cx - notch, stub_y - notch), (cx + notch, stub_y + notch)], fill=_BOTTOM)
    for x in range(left + 50, right - 50, 34):
        draw.line([(x, stub_y), (x + 16, stub_y)], fill=_LINE, width=3)
    rail = _TYPE_COLORS.get(str(view["card"].get("venue_type")), _MUTED)
    draw.rectangle([(left, top + 60), (left + 8, top + 300)], fill=rail)

    inner = right - left - 120
    x = left + 60
    y = top + 70
    for line in _wrap(draw, lines["title"], f_title, inner, 3):
        draw.text((x, y), line, font=f_title, fill=_INK)
        y += 92
    y += 24
    if lines.get("kind"):
        f_kind = _font("Inter-SemiBold.ttf", 44)
        for line in _wrap(draw, lines["kind"], f_kind, inner, 2):
            draw.text((x, y), line, font=f_kind, fill=_ACCENT)
            y += 58
        y += 16
    else:
        y += 16
    if lines["time"]:
        draw.text((x, y), lines["day"], font=f_day, fill=_MUTED)
        y += 70
        draw.text((x - 8, y), lines["time"], font=f_time, fill=_ACCENT)
        y += 240
    else:
        for line in _wrap(draw, lines["big"], f_big, inner, 4):
            draw.text((x, y), line, font=f_big, fill=_ACCENT)
            y += 92
        y += 20
    for line in _wrap(draw, lines["sub"], f_sub, inner, 2):
        draw.text((x, min(y, stub_y - 120)), line, font=f_sub, fill=_MUTED)
        y += 56
    rows = lines.get("rows")
    if rows:
        # Подборка: одна площадка — одна строка «название …… время». Раньше это был один
        # абзац с «…» в конце, и половина мест обрезалась на полуслове.
        f_row = _font("Inter-SemiBold.ttf", 44)
        f_row_time = _font("Inter-Bold.ttf", 44)
        row_h = 84
        limit = stub_y - 70
        # Место под одну нижнюю строку, чтобы она не села на корешок «Сканируй QR».
        has_tail = bool(str(lines.get("rows_note") or "") or str(lines.get("rows_cta") or ""))
        reserve = 72 if has_tail else 0
        room = max(1, (limit - y - reserve) // row_h)
        shown = rows[:room]
        draw.line([(x, y), (x + inner, y)], fill=_LINE, width=2)
        for name, when in shown:
            tw = int(draw.textlength(when, font=f_row_time)) + 30 if when else 0
            label = _wrap(draw, name, f_row, inner - tw, 1)[0]
            draw.text((x, y + 16), label, font=f_row, fill=_INK)
            if when:
                draw.text((x + inner - tw + 30, y + 16), when, font=f_row_time, fill=_ACCENT)
            y += row_h
            draw.line([(x, y), (x + inner, y)], fill=_LINE, width=2)
        # Хвост объясняет, что список на билете — срез, а не весь город.
        # В сторис ссылка не нажимается: дочитывают по QR на корешке.
        # «и ещё 1» — это строка, которая не влезла в билет, а не ещё один сеанс.
        # Рядом с «в другие дни ещё 104» она читается как сломанный счётчик.
        # Если есть честная подпись («Все 110 сеансов — сканируй QR»), рисуем её.
        tail: list[str] = []
        note = str(lines.get("rows_note") or "")
        cta = str(lines.get("rows_cta") or "")
        if note:
            tail.extend(_wrap(draw, note, f_sub, inner, 2))
        if cta:
            tail.extend(_wrap(draw, cta, f_sub, inner, 2))
        elif len(rows) > len(shown):
            hidden = len(rows) - len(shown)
            tail.append(f"и ещё {hidden} — сканируй QR")
        for line in tail:
            if y > stub_y - 56:
                break
            draw.text((x, y + 16), line, font=f_sub, fill=_MUTED)
            y += 52
    elif lines.get("extra"):
        y += 16
        for line in _wrap(draw, lines["extra"].replace(" · ", "  ·  "), f_sub, inner, 3):
            if y > stub_y - 80:
                break
            draw.text((x, y), line, font=f_sub, fill=_MUTED)
            y += 56

    qr = _story_qr_image(share_url, _STORY_QR_SIZE)
    stub_h = bottom - stub_y
    if qr is not None:
        qx = x + inner - _STORY_QR_SIZE
        qy = stub_y + (stub_h - _STORY_QR_SIZE) // 2
        img.paste(qr, (qx, qy))
    # Корешок: крупный GLIDE + QR. Путь /p/… не рисуем — в сторис не кликается и ломает верстку.
    brand_lines = ("GLIDE", "карта льда", "Сканируй QR")
    line_heights = (96, 50, 44)
    block_h = sum(line_heights) + 12
    by = stub_y + max(36, (stub_h - block_h) // 2)
    draw.text((x, by), brand_lines[0], font=f_brand_lg, fill=_ACCENT)
    by += line_heights[0]
    draw.text((x, by), brand_lines[1], font=f_brand_tag, fill=_INK)
    by += line_heights[1]
    draw.text((x, by), brand_lines[2], font=f_brand_hint, fill=_MUTED)
    return img


_INVITE_TOP = (18, 51, 60)
_INVITE_BOTTOM = (10, 28, 34)
_INVITE_INK = (232, 244, 246)
_INVITE_MUTED = (138, 160, 168)
_INVITE_KIND = (106, 128, 136)
_INVITE_SERIAL = (106, 144, 152)
_INVITE_WHEN = (61, 214, 198)


def _invite_panel(size: tuple[int, int]) -> Image.Image:
    w, h = size
    img = Image.new("RGB", size, _INVITE_BOTTOM)
    draw = ImageDraw.Draw(img)
    for y in range(h):
        t = y / max(1, h - 1)
        color = tuple(int(_INVITE_TOP[i] + (_INVITE_BOTTOM[i] - _INVITE_TOP[i]) * t) for i in range(3))
        draw.line([(0, y), (w, y)], fill=color)
    return img


def _invite_headline(kicker: str) -> str:
    if "КАТАТЬСЯ" in (kicker or ""):
        return "Погнали кататься?"
    return "Погнали?"


def _draw_lines(
    draw: ImageDraw.ImageDraw,
    lines: list[str],
    *,
    xy: tuple[int, int],
    font: Any,
    fill: tuple[int, int, int],
    step: int,
) -> int:
    x, y = xy
    for line in lines:
        draw.text((x, y), line, font=font, fill=fill)
        y += step
    return y


def _render_invite_og(
    lines: Mapping[str, str],
    *,
    cover_bytes: bytes | None,
) -> Image.Image:
    """Горизонтальная карточка: фото ~42%, справа приглашение. Не билет.

    Текст не кучей у верхнего края: заголовок сверху, дата по центру панели,
    слово Glide стоит на нижней кромке — иначе бренд теряется в строке «ПРИГЛАШЕНИЕ».
    """
    w, h = OG_SIZE
    img = _invite_panel(OG_SIZE)
    photo_w = int(w * 0.42)
    if paste_cover(img, cover_bytes, (0, 0, photo_w, h), focus=(0.5, 0.35)):
        fade_edge(img, (0, 0, photo_w, h), side="right", width=56, color=_INVITE_BOTTOM)
    draw = ImageDraw.Draw(img)
    draw.polygon([(w - 72, 0), (w, 0), (w, 72)], fill=_INVITE_WHEN)
    left = photo_w + 48
    inner = w - left - 48
    f_serial = _font("Inter-SemiBold.ttf", 26)
    f_title = _font("Inter-Bold.ttf", 56)
    f_place = _font("Inter-Regular.ttf", 32)
    f_kind = _font("Inter-Regular.ttf", 28)
    f_when = _font("Inter-Bold.ttf", 52)
    f_price = _font("Inter-Regular.ttf", 28)
    f_brand = _font("Inter-Bold.ttf", 48)
    y = 44
    y = _draw_lines(draw, ["ПРИГЛАШЕНИЕ"], xy=(left, y), font=f_serial, fill=_INVITE_SERIAL, step=36)
    y += 10
    y = _draw_lines(
        draw,
        _wrap(draw, _invite_headline(lines["kicker"]), f_title, inner, 2),
        xy=(left, y),
        font=f_title,
        fill=_INVITE_INK,
        step=66,
    )
    y += 12
    y = _draw_lines(
        draw,
        _wrap(draw, lines["title"], f_place, inner, 2),
        xy=(left, y),
        font=f_place,
        fill=_INVITE_MUTED,
        step=40,
    )
    if lines.get("kind"):
        y += 2
        y = _draw_lines(
            draw,
            _wrap(draw, lines["kind"], f_kind, inner, 2),
            xy=(left, y),
            font=f_kind,
            fill=_INVITE_KIND,
            step=36,
        )
    when = _wrap(draw, lines["big"], f_when, inner, 2)
    price = _wrap(draw, lines.get("sub") or "", f_price, inner, 1) if lines.get("sub") else []
    facts_h = len(when) * 62 + (10 + 34 if price else 0)
    brand_y = h - 44 - 48
    rule_y = brand_y - 24
    facts_y = max(y + 28, rule_y - 20 - facts_h)
    y = _draw_lines(draw, when, xy=(left, facts_y), font=f_when, fill=_INVITE_WHEN, step=62)
    if price:
        y += 8
        _draw_lines(draw, price, xy=(left, y), font=f_price, fill=_INVITE_MUTED, step=34)
    draw.line([(left, rule_y), (left + inner, rule_y)], fill=(42, 74, 82), width=2)
    draw.text((left, brand_y), "Glide", font=f_brand, fill=_INVITE_WHEN)
    return img


def _render_invite_story(
    lines: Mapping[str, str],
    *,
    share_url: str,
    cover_bytes: bytes | None,
) -> Image.Image:
    """Сторис: фото сверху ~48%, тот же текст. QR внизу — картинка в сторис не кликается."""
    w, h = STORY_SIZE
    img = _invite_panel(STORY_SIZE)
    photo_h = int(h * 0.48)
    if paste_cover(img, cover_bytes, (0, 0, w, photo_h), focus=(0.5, 0.38)):
        fade_edge(img, (0, 0, w, photo_h), side="bottom", width=72, color=_INVITE_BOTTOM)
    draw = ImageDraw.Draw(img)
    draw.polygon([(w - 96, 0), (w, 0), (w, 96)], fill=_INVITE_WHEN)
    x = 72
    inner = w - x * 2
    y = photo_h + 56
    f_serial = _font("Inter-SemiBold.ttf", 34)
    f_title = _font("Inter-Bold.ttf", 84)
    f_place = _font("Inter-Regular.ttf", 46)
    f_kind = _font("Inter-Regular.ttf", 40)
    f_when = _font("Inter-Bold.ttf", 76)
    f_price = _font("Inter-Regular.ttf", 40)
    f_brand = _font("Inter-Bold.ttf", 72)
    f_hint = _font("Inter-Regular.ttf", 32)
    y = _draw_lines(draw, ["ПРИГЛАШЕНИЕ"], xy=(x, y), font=f_serial, fill=_INVITE_SERIAL, step=48)
    y += 16
    y = _draw_lines(
        draw,
        _wrap(draw, _invite_headline(lines["kicker"]), f_title, inner, 2),
        xy=(x, y),
        font=f_title,
        fill=_INVITE_INK,
        step=98,
    )
    y += 16
    y = _draw_lines(
        draw,
        _wrap(draw, lines["title"], f_place, inner, 2),
        xy=(x, y),
        font=f_place,
        fill=_INVITE_MUTED,
        step=56,
    )
    if lines.get("kind"):
        y += 4
        y = _draw_lines(
            draw,
            _wrap(draw, lines["kind"], f_kind, inner, 2),
            xy=(x, y),
            font=f_kind,
            fill=_INVITE_KIND,
            step=50,
        )
    when = _wrap(draw, lines["big"], f_when, inner, 2)
    price = _wrap(draw, lines.get("sub") or "", f_price, inner, 2) if lines.get("sub") else []
    qr = _story_qr_image(share_url, _STORY_QR_SIZE)
    foot_h = _STORY_QR_SIZE if qr is not None else 88
    foot_y = h - 64 - foot_h
    # Дата сразу под местом. Пустое место остаётся над «Glide» и QR, а не дырой в тексте.
    facts_y = y + 28
    y = _draw_lines(draw, when, xy=(x, facts_y), font=f_when, fill=_INVITE_WHEN, step=88)
    if price:
        y += 10
        _draw_lines(draw, price, xy=(x, y), font=f_price, fill=_INVITE_MUTED, step=50)
    if qr is not None:
        img.paste(qr, (x + inner - _STORY_QR_SIZE, foot_y))
        draw.text((x, foot_y + 8), "Glide", font=f_brand, fill=_INVITE_WHEN)
        draw.text((x, foot_y + 96), "Сканируй QR", font=f_hint, fill=_INVITE_MUTED)
    else:
        draw.text((x, foot_y), "Glide", font=f_brand, fill=_INVITE_WHEN)
    return img


def render_place_card(
    view: Mapping[str, Any],
    *,
    invite: bool = False,
    story: bool = False,
    share_url: str = "",
    display_path: str = "",
    display_url: str = "",
    cover_bytes: bytes | None = None,
) -> bytes:
    lines = card_lines(view, invite=invite)
    dp = display_path or display_url
    if invite and lines["kicker"].startswith("ПОГНАЛИ"):
        img = (
            _render_invite_story(lines, share_url=share_url, cover_bytes=cover_bytes)
            if story
            else _render_invite_og(lines, cover_bytes=cover_bytes)
        )
    else:
        img = (
            _render_story(view, lines, share_url=share_url, display_path=dp)
            if story
            else _render_og(view, lines)
        )
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _slot_day(slot: Mapping[str, Any]) -> date | None:
    local = slot.get("local_date")
    if isinstance(local, datetime):
        return local.date()
    if isinstance(local, date):
        return local
    if isinstance(local, str) and len(local) >= 10:
        try:
            return date.fromisoformat(local[:10])
        except ValueError:
            return None
    return None


def _collect_sessions(view: Mapping[str, Any]) -> list[tuple[date, str, str]]:
    """Все сеансы, которые уже лежат на подборке: день, время, название."""
    from src.application.selection_page import _view_slots

    found: list[tuple[date, str, str]] = []
    for item in view.get("items") or []:
        name = str(item.get("name") or "")
        for slot in _view_slots(view, item):
            if not isinstance(slot, Mapping):
                continue
            day = _slot_day(slot)
            hhmm = str(slot.get("starts_at_local") or "")[:5]
            if day is None or ":" not in hhmm:
                continue
            found.append((day, hhmm, name))
    found.sort(key=lambda row: (row[0], row[1], row[2].casefold()))
    return found


def _one_session_per_place(
    sessions: list[tuple[date, str, str]],
) -> list[tuple[date, str, str]]:
    """Ближайший сеанс каждой площадки — билет города, а не четыре слота одного ТЦ."""
    seen: set[str] = set()
    out: list[tuple[date, str, str]] = []
    for row in sessions:
        if row[2] in seen:
            continue
        seen.add(row[2])
        out.append(row)
    return out


def _interleave_places(rows: list[tuple[date, str, str]]) -> list[tuple[date, str, str]]:
    """Сначала по одному сеансу каждой площадки, потом вторые и т. д.

    Строго по времени билет выходных начинался с четырёх строк одного ТЦ Замок,
    и город выглядел так, будто лёд есть только там.
    """
    by_place: dict[str, list[tuple[date, str, str]]] = {}
    for row in rows:
        by_place.setdefault(row[2], []).append(row)
    out: list[tuple[date, str, str]] = []
    depth = 0
    while len(out) < len(rows):
        out.extend(sorted(group[depth] for group in by_place.values() if len(group) > depth))
        depth += 1
    return out


def _row_when(row: tuple[date, str, str], *, with_day: bool) -> str:
    day, hhmm, _name = row
    return f"{_WEEKDAYS_SHORT[day.weekday()]} {hhmm}" if with_day else hhmm


def selection_story_board(
    view: Mapping[str, Any], *, today: date | None = None
) -> dict[str, Any]:
    """Срез билета подборки: что показать и что честно оставить за QR.

    Пустая площадка на лёд не попадает. Без окна это вся подборка города:
    ближайший сеанс каждой площадки и счёт всех сеансов, а не «Сегодня вечером».
    Окно «вечером / сегодня / выходные» уже само есть ответ — его не режем.
    Заточка и центры — про место, не про слот.
    """
    from src.application.selection_page import (
        absolute_window_phrase,
        selection_share_description,
    )

    if not view.get("skating"):
        rows = [(str(item.get("name") or ""), "") for item in view.get("items") or []]
        return {
            "headline": selection_share_description(view),
            "rows": rows,
            "note": "",
            "image_cta": "",
            "text_cta": "",
        }
    sessions = _collect_sessions(view)
    if today is not None:
        sessions = [row for row in sessions if row[0] >= today]
    if not sessions:
        # Сеансов нет совсем — билет про места, как лента. Пустые строки рядом
        # с живым льдом по-прежнему не рисуем: этот возврат только для пустого льда.
        rows = [(str(item.get("name") or ""), "") for item in view.get("items") or []]
        return {
            "headline": selection_share_description(view),
            "rows": rows,
            "note": "",
            "image_cta": "",
            "text_cta": "",
        }
    window = view.get("window")
    if window and not view.get("window_empty"):
        headline = absolute_window_phrase(window) or "Сеансы"
        hero = _interleave_places(sessions)
        # Окно «Сб–Вс» — два дня: «10:15» без дня не говорит, суббота это или воскресенье.
        with_day = len({row[0] for row in hero}) > 1
    else:
        headline = selection_share_description(view)
        hero = _one_session_per_place(sessions)
        with_day = True
    total = int(view.get("session_count") or 0)
    more = total > len(hero) or len(sessions) > len(hero)
    if more and total:
        noun = plural_ru(total, "сеанс", "сеанса", "сеансов")
        image_cta = f"Все {total} {noun} — сканируй QR"
        text_cta = f"Все {total} {noun} — по ссылке"
    elif more:
        image_cta = "Все сеансы — сканируй QR"
        text_cta = "Все сеансы — по ссылке"
    else:
        image_cta = "Цены и адреса — сканируй QR"
        text_cta = "Цены и адреса — по ссылке"
    return {
        "headline": headline,
        "rows": [(row[2], _row_when(row, with_day=with_day)) for row in hero],
        "note": "",
        "image_cta": image_cta,
        "text_cta": text_cta,
    }


def selection_story_rows(view: Mapping[str, Any], *, today: date | None = None) -> list[tuple[str, str]]:
    """Строки героя билета. Пустая площадка сюда не входит."""
    rows = selection_story_board(view, today=today)["rows"]
    return [(str(name), str(when)) for name, when in rows]


def render_selection_card(view: Mapping[str, Any], *, story: bool = False) -> bytes:
    """og.png / story.png подборки: удобный срез сеансов, а не два ближайших слота."""
    from src.application.selection_page import (
        absolute_window_phrase,
        selection_share_title,
    )

    board = selection_story_board(view)
    # Даты окна — ровно один раз. Раньше «Сб, 17 окт – Вс, 18 окт» стояло и в kicker,
    # и в заголовке, и акцентной строкой. На картинке заголовок без дат; если акцентная
    # строка уже и есть эти даты — kicker просто «Карта льда».
    title = selection_share_title(view, with_window=False)
    full_title = selection_share_title(view)
    window = view.get("window")
    phrase = absolute_window_phrase(window) if window and full_title != title else ""
    if phrase and phrase not in str(board["headline"]):
        kicker = f"Карта льда · {phrase}"
    else:
        kicker = "Карта льда"
    preview = [f"{name} {when}".strip() for name, when in board["rows"][:3]]
    if board["note"]:
        preview.append(str(board["note"]))
    lines = {
        "kicker": kicker.upper(),
        "title": title,
        "big": str(board["headline"]),
        "sub": " · ".join(bit for bit in preview if bit),
        "foot": "Расписание, цены и адреса — по ссылке",
    }
    fake_view = {"card": {"venue_type": view.get("venue") or "ice"}}
    if story:
        lines = {
            **lines,
            "day": "",
            "time": "",
            "sub": "",
            "rows": board["rows"],
            "rows_note": board["note"],
            "rows_cta": board["image_cta"],
        }
        img = _render_story(
            fake_view,
            lines,
            share_url=str(view.get("share_url") or ""),
            display_path=str(view.get("display_path") or view.get("display_url") or ""),
        )
    else:
        img = _render_og(fake_view, lines)
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()
