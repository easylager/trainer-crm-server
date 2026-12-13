"""Три страницы города стиля B. Вариант — по числу катков и schedule_mode, не по имени.

«Неделя» и «Лёд рядом» — по одному запросу. Нет строки — нет блока.
"""

from __future__ import annotations

import html as html_lib
import json
from datetime import date, datetime, timedelta
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.ice_city_day import DEFAULT_TIMEZONE, city_slug, plural_ru
from src.application.style_b import b_photo_url, section, tile_html
from src.application.week_grid import collapse_even_grid
from src.shared.currency import currency_label_ru
from src.shared.ice_discovery_scope import PUBLIC_ARENA_VISIBLE_SQL, public_scope_params
from src.shared.public_display import format_clock, format_public_name

VARIANT_MANY = "many"
VARIANT_ONE = "one"
VARIANT_PHONE = "phone"

NEARBY_RINK_MAX_KM = 40.0
NEARBY_CITY_MAX_KM = 80.0
NEARBY_SESSION_HORIZON_DAYS = 7

_WEEK_SQL = text(
    f"""
    /* task246-week */
    SELECT s.id, s.local_date, s.starts_at_local, s.ends_at_local, s.starts_at_utc,
           s.capacity_note, s.capacity_checked_at,
           s.price_adult_minor, s.price_child_minor, s.price_rental_minor, s.currency_code
    FROM ice_sessions s
    JOIN arenas a ON a.id = s.arena_id
    LEFT JOIN arena_profiles p ON p.arena_id = a.id
    JOIN cities c ON c.id = a.city_id
    WHERE s.arena_id = :arena_id
      AND {PUBLIC_ARENA_VISIBLE_SQL}
      AND s.status = 'active'
      AND s.kind IN ('public_skate', 'open_ice')
      AND s.local_date >= :dfrom AND s.local_date < :dto
      AND (s.valid_until IS NULL OR s.valid_until >= :now)
    ORDER BY s.local_date, s.starts_at_local, s.id
    """
)

_NEARBY_SQL = text(
    f"""
    /* nearby-city-fallback-80km */
    WITH points AS (
        SELECT c.id AS city_id, c.name,
               AVG(a.latitude) AS lat,
               AVG(a.longitude) AS lon,
               COUNT(DISTINCT a.id)::int AS rink_count
        FROM cities c
        JOIN arenas a ON a.city_id = c.id
        LEFT JOIN arena_profiles p ON p.arena_id = a.id
        WHERE c.id <> :city_id
          AND a.latitude IS NOT NULL AND a.longitude IS NOT NULL
          AND COALESCE(a.venue_type, 'ice') IN ('ice', 'outdoor')
          AND {PUBLIC_ARENA_VISIBLE_SQL}
        GROUP BY c.id, c.name
    ),
    nxt AS (
        SELECT DISTINCT ON (a.city_id)
               a.city_id, s.local_date, s.starts_at_local
        FROM ice_sessions s
        JOIN arenas a ON a.id = s.arena_id
        LEFT JOIN arena_profiles p ON p.arena_id = a.id
        JOIN cities c ON c.id = a.city_id
        WHERE {PUBLIC_ARENA_VISIBLE_SQL}
          AND s.status = 'active'
          AND s.kind IN ('public_skate', 'open_ice')
          AND s.starts_at_utc >= :now AND s.starts_at_utc < :win_to
          AND (s.valid_until IS NULL OR s.valid_until >= :now)
        ORDER BY a.city_id, s.starts_at_utc, s.id
    ),
    ph AS (
        SELECT DISTINCT ON (a.city_id) a.city_id, m.variants AS photo_variants, m.display_tone
        FROM arenas a
        LEFT JOIN arena_profiles p ON p.arena_id = a.id
        JOIN cities c ON c.id = a.city_id
        JOIN media m ON m.owner_type = 'arena' AND m.owner_id = a.id AND m.status = 'published'
        WHERE {PUBLIC_ARENA_VISIBLE_SQL}
          AND COALESCE(a.venue_type, 'ice') IN ('ice', 'outdoor')
        ORDER BY a.city_id, m.sort_order, m.id
    ),
    ranked AS (
        SELECT points.city_id, points.name, points.rink_count,
               nxt.local_date, nxt.starts_at_local, ph.photo_variants, ph.display_tone,
               (6371 * acos(LEAST(1.0, GREATEST(-1.0,
                  cos(radians(:olat)) * cos(radians(points.lat))
                  * cos(radians(points.lon) - radians(:olon))
                  + sin(radians(:olat)) * sin(radians(points.lat))
               )))) AS distance_km
        FROM points
        JOIN nxt ON nxt.city_id = points.city_id
        LEFT JOIN ph ON ph.city_id = points.city_id
    )
    SELECT * FROM ranked
    WHERE distance_km <= :max_km
    ORDER BY distance_km, city_id
    LIMIT 3
    """
)

_NEARBY_RINKS_SQL = text(
    f"""
    /* nearby-rinks-40km */
    WITH peers AS (
        SELECT a.id AS arena_id, a.name, a.latitude, a.longitude,
               p.slug, c.id AS city_id, c.name AS city_name
        FROM arenas a
        LEFT JOIN arena_profiles p ON p.arena_id = a.id
        JOIN cities c ON c.id = a.city_id
        WHERE c.id <> :city_id
          AND a.latitude IS NOT NULL AND a.longitude IS NOT NULL
          AND p.slug IS NOT NULL AND BTRIM(p.slug) <> ''
          AND COALESCE(a.venue_type, 'ice') IN ('ice', 'outdoor')
          AND {PUBLIC_ARENA_VISIBLE_SQL}
    ),
    nxt AS (
        SELECT DISTINCT ON (s.arena_id)
               s.arena_id, s.local_date, s.starts_at_local, s.starts_at_utc,
               s.capacity_note, s.capacity_checked_at
        FROM ice_sessions s
        JOIN peers pe ON pe.arena_id = s.arena_id
        WHERE s.status = 'active'
          AND s.kind IN ('public_skate', 'open_ice')
          AND s.starts_at_utc >= :now AND s.starts_at_utc < :win_to
          AND (s.valid_until IS NULL OR s.valid_until >= :now)
        ORDER BY s.arena_id, s.starts_at_utc, s.id
    ),
    ph AS (
        SELECT DISTINCT ON (m.owner_id) m.owner_id AS arena_id,
               m.variants AS photo_variants, m.display_tone
        FROM media m
        JOIN peers pe ON pe.arena_id = m.owner_id
        WHERE m.owner_type = 'arena' AND m.status = 'published'
        ORDER BY m.owner_id, m.sort_order, m.id
    ),
    ranked AS (
        SELECT pe.arena_id, pe.name, pe.slug, pe.city_name,
               nxt.local_date, nxt.starts_at_local, nxt.starts_at_utc,
               nxt.capacity_note, nxt.capacity_checked_at,
               ph.photo_variants, ph.display_tone,
               (6371 * acos(LEAST(1.0, GREATEST(-1.0,
                  cos(radians(:olat)) * cos(radians(pe.latitude))
                  * cos(radians(pe.longitude) - radians(:olon))
                  + sin(radians(:olat)) * sin(radians(pe.latitude))
               )))) AS distance_km
        FROM peers pe
        JOIN nxt ON nxt.arena_id = pe.arena_id
        LEFT JOIN ph ON ph.arena_id = pe.arena_id
    )
    SELECT * FROM ranked
    WHERE distance_km <= :max_km
    ORDER BY distance_km, arena_id
    LIMIT 3
    """
)

#: Другие катки того же города (для страницы места в Минске и т.п.).
_NEARBY_ARENAS_SQL = text(
    f"""
    /* place-nearby-same-city */
    WITH peers AS (
        SELECT a.id AS arena_id, a.name, a.latitude, a.longitude, p.slug, c.name AS city_name
        FROM arenas a
        LEFT JOIN arena_profiles p ON p.arena_id = a.id
        JOIN cities c ON c.id = a.city_id
        WHERE a.city_id = :city_id
          AND a.id <> :arena_id
          AND a.latitude IS NOT NULL AND a.longitude IS NOT NULL
          AND p.slug IS NOT NULL AND BTRIM(p.slug) <> ''
          AND COALESCE(a.venue_type, 'ice') IN ('ice', 'outdoor')
          AND {PUBLIC_ARENA_VISIBLE_SQL}
    ),
    nxt AS (
        SELECT DISTINCT ON (s.arena_id)
               s.arena_id, s.local_date, s.starts_at_local, s.starts_at_utc,
               s.capacity_note, s.capacity_checked_at
        FROM ice_sessions s
        JOIN peers pe ON pe.arena_id = s.arena_id
        WHERE s.status = 'active'
          AND s.kind IN ('public_skate', 'open_ice')
          AND s.starts_at_utc >= :now AND s.starts_at_utc < :win_to
          AND (s.valid_until IS NULL OR s.valid_until >= :now)
        ORDER BY s.arena_id, s.starts_at_utc, s.id
    ),
    ph AS (
        SELECT DISTINCT ON (m.owner_id) m.owner_id AS arena_id, m.variants AS photo_variants, m.display_tone
        FROM media m
        JOIN peers pe ON pe.arena_id = m.owner_id
        WHERE m.owner_type = 'arena' AND m.status = 'published'
        ORDER BY m.owner_id, m.sort_order, m.id
    )
    SELECT pe.arena_id, pe.name, pe.slug, pe.city_name,
           nxt.local_date, nxt.starts_at_local, nxt.starts_at_utc,
           nxt.capacity_note, nxt.capacity_checked_at,
           ph.photo_variants, ph.display_tone,
           (6371 * acos(LEAST(1.0, GREATEST(-1.0,
              cos(radians(:olat)) * cos(radians(pe.latitude))
              * cos(radians(pe.longitude) - radians(:olon))
              + sin(radians(:olat)) * sin(radians(pe.latitude))
           )))) AS distance_km
    FROM peers pe
    JOIN nxt ON nxt.arena_id = pe.arena_id
    LEFT JOIN ph ON ph.arena_id = pe.arena_id
    ORDER BY distance_km, pe.arena_id
    LIMIT 3
    """
)


def choose_city_variant(places: list[Mapping[str, Any]]) -> str:
    """Много катков, один каток с расписанием или город, где катание только по телефону."""
    rinks = [p for p in places if str(p.get("venue_type") or "ice") in ("ice", "outdoor")]
    if not rinks:
        return VARIANT_MANY
    modes = {str(p.get("schedule_mode") or "auto") for p in rinks}
    if modes == {"phone"}:
        return VARIANT_PHONE
    if len(rinks) == 1:
        return VARIANT_ONE
    return VARIANT_MANY


def _esc(value: Any) -> str:
    return html_lib.escape(str(value if value is not None else ""), quote=True)


def _as_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return None


def _clock(value: Any) -> str:
    return format_clock(str(value or ""))


def _money(minor: Any, currency: str) -> str:
    if minor is None:
        return ""
    major = int(minor) / 100
    if major == int(major):
        body = str(int(major))
    else:
        body = f"{major:.2f}".replace(".", ",")
    return f"{body} {currency_label_ru(currency)}"


def _money_body(minor: int) -> str:
    """``850`` → ``"8,50"``, ``900`` → ``"9"``: число без валюты, копейки через запятую."""
    return _money(minor, "BYN").rsplit(" ", 1)[0]


def money_range_body(values: Any) -> str:
    """Диапазон цен без валюты: «11–12», при одной цене — «12». Нет цен — пусто."""
    nums = [int(v) for v in values if v is not None]
    if not nums:
        return ""
    lo, hi = min(nums), max(nums)
    return _money_body(lo) if lo == hi else f"{_money_body(lo)}–{_money_body(hi)}"


def money_range(values: Any, currency: str) -> str:
    """«11–12 BYN» — все цены недели, а не первая попавшаяся (PDEC-030). Нет цен — пусто."""
    body = money_range_body(values)
    return f"{body} {currency_label_ru(currency)}" if body else ""


def city_origin(places: list[Mapping[str, Any]]) -> tuple[float, float] | None:
    lats = [float(p["latitude"]) for p in places if p.get("latitude") is not None and p.get("longitude") is not None]
    lons = [float(p["longitude"]) for p in places if p.get("latitude") is not None and p.get("longitude") is not None]
    if not lats:
        return None
    return sum(lats) / len(lats), sum(lons) / len(lons)


def price_sentence(rows: list[Mapping[str, Any]], *, has_rental: bool, has_sharpening: bool) -> str:
    """Одна фраза из цен, которые есть. Нет взрослого билета — пусто.

    Цены разные в разные дни — диапазон по всем сеансам («11–12 BYN»), а не цена первого.
    """
    currency = str(next((r.get("currency_code") for r in rows if r.get("currency_code")), "BYN"))
    adult = money_range((r.get("price_adult_minor") for r in rows), currency)
    if not adult:
        return ""
    child = money_range((r.get("price_child_minor") for r in rows), currency)
    text = f"Взрослый билет — {adult}"
    if child:
        text += f", детский — {child}"
    extras: list[str] = []
    rental_price = any(r.get("price_rental_minor") is not None for r in rows)
    if has_rental or rental_price:
        extras.append("прокат")
    if has_sharpening:
        extras.append("заточка")
    if extras:
        text += ". Есть " + " и ".join(extras)
    return text


def week_days(rows: list[Mapping[str, Any]], *, today: date) -> list[dict[str, Any]]:
    by_day: dict[date, list[dict[str, Any]]] = {}
    for row in rows:
        day = _as_date(row.get("local_date"))
        clock = _clock(row.get("starts_at_local"))
        if day is None or not clock:
            continue
        sid = row.get("id")
        slot: dict[str, Any] = {"time": clock, "id": int(sid) if sid is not None else None}
        note = str(row.get("capacity_note") or "").strip()
        if note:
            slot["capacity_note"] = note
        by_day.setdefault(day, []).append(slot)
    out: list[dict[str, Any]] = []
    for day in sorted(by_day):
        sessions = sorted(by_day[day], key=lambda item: item["time"])
        times = [item["time"] for item in sessions]
        out.append(
            {
                "date": day,
                "weekend": day.weekday() >= 5,
                "label": "сегодня" if day == today else "завтра" if day == today + timedelta(days=1) else _weekday(day),
                "times": times,
                "sessions": sessions,
                "collapsed": collapse_even_grid(times),
            }
        )
    return out


def _weekday(day: date) -> str:
    return ("пн", "вт", "ср", "чт", "пт", "сб", "вс")[day.weekday()]


def _seat_suffix(row: Mapping[str, Any], now: datetime) -> str:
    from src.application.session_load import public_seat_label

    label = public_seat_label(
        row.get("capacity_note"),
        checked_at=row.get("capacity_checked_at"),
        starts_at=row.get("starts_at_utc"),
        now=now,
    )
    return f" · {label}" if label else ""


def _km(distance: float) -> str:
    if distance < 1:
        return "меньше километра"
    return f"{round(distance)} км"


async def load_week(
    session: AsyncSession,
    *,
    arena_id: int,
    today: date,
    now: datetime,
) -> list[dict[str, Any]]:
    rows = (
        (
            await session.execute(
                _WEEK_SQL,
                {
                    "arena_id": arena_id,
                    "dfrom": today,
                    "dto": today + timedelta(days=7),
                    "now": now,
                    **public_scope_params(),
                },
            )
        )
        .mappings()
        .all()
    )
    from src.application.session_load import is_cash_seat_note, shown_capacity_note

    out = [dict(row) for row in rows]
    for row in out:
        if is_cash_seat_note(row.get("capacity_note")):
            row["capacity_note"] = shown_capacity_note(
                row.get("capacity_note"),
                checked_at=row.get("capacity_checked_at"),
                starts_at=row.get("starts_at_utc"),
                now=now,
            )
    return out


def nearby_section_html(
    items: list[Mapping[str, Any]] | None,
    *,
    title: str,
    track_attrs_for: Any = None,
) -> str:
    """Блок «Лёд рядом» — карточки городов или катков. Пустой список → пустая строка."""
    rows = list(items or [])
    if not rows:
        return ""
    tiles: list[str] = []
    for pos, item in enumerate(rows, start=1):
        name = format_public_name(str(item.get("name") or ""))
        line = str(item.get("line") or "").strip()
        if not line:
            n = int(item.get("rink_count") or 0)
            line = f"{n}\u00a0{plural_ru(n, 'каток', 'катка', 'катков')} · {item.get('when')} в\u00a0{item.get('time')}"
        href = str(item.get("href") or "").strip() or f"/c/{city_slug(str(item.get('name') or ''))}"
        extra = ""
        if callable(track_attrs_for):
            extra = str(track_attrs_for(item, pos, href) or "").strip()
        tiles.append(
            tile_html(
                href=href,
                name=name,
                line=line,
                photo_url=item.get("photo_url"),
                photo_alt=name,
                toned=bool(item.get("display_tone")),
                badge=str(item.get("distance") or ""),
                extra_attrs=extra,
            )
        )
    more = f'<a class="b-more" href="/#cities">{_esc("Все города")}</a>'
    return section(title, f'<div class="b-scroll">{"".join(tiles)}</div>', aside_html=more, klass="b-sec--flush")


_MONTH_SHORT = ("янв", "фев", "мар", "апр", "май", "июн", "июл", "авг", "сен", "окт", "ноя", "дек")


def _nearby_when(day: date | None, today: date, *, horizon_days: int = 2) -> str | None:
    if day is None:
        return None
    delta = (day - today).days
    if delta < 0 or delta >= horizon_days:
        return None
    if delta == 0:
        return "сегодня"
    if delta == 1:
        return "завтра"
    wd = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")[day.weekday()]
    return f"{wd} {day.day} {_MONTH_SHORT[day.month - 1]}"


def _nearby_win_to(today: date, *, horizon_days: int) -> datetime:
    tz = ZoneInfo(DEFAULT_TIMEZONE)
    start = datetime(today.year, today.month, today.day, tzinfo=tz)
    return start + timedelta(days=horizon_days)


def _photo_variants(raw: Any) -> Mapping[str, Any]:
    variants = raw
    if isinstance(variants, str):
        variants = json.loads(variants)
    return variants if isinstance(variants, Mapping) else {}


async def load_nearby(
    session: AsyncSession,
    *,
    city_id: int,
    origin: tuple[float, float],
    today: date,
    now: datetime,
) -> list[dict[str, Any]]:
    """Ближайшие катки (40 км) или города (80 км) с сеансом в ближайшие 7 суток."""
    from src.application.place_links import place_path

    horizon = NEARBY_SESSION_HORIZON_DAYS
    win_to = _nearby_win_to(today, horizon_days=horizon)
    params = {
        "city_id": city_id,
        "olat": origin[0],
        "olon": origin[1],
        "win_to": win_to,
        "now": now,
        **public_scope_params(),
    }
    rink_rows = (
        (
            await session.execute(
                _NEARBY_RINKS_SQL,
                {**params, "max_km": NEARBY_RINK_MAX_KM},
            )
        )
        .mappings()
        .all()
    )
    if rink_rows:
        out: list[dict[str, Any]] = []
        for row in rink_rows:
            day = _as_date(row.get("local_date"))
            when = _nearby_when(day, today, horizon_days=horizon)
            if when is None:
                continue
            clock = _clock(row.get("starts_at_local"))
            city_name = str(row.get("city_name") or "")
            variants = _photo_variants(row.get("photo_variants"))
            out.append(
                {
                    "kind": "arena",
                    "name": str(row["name"]),
                    "href": place_path(city_name=city_name, slug=str(row["slug"] or "")),
                    "line": f"{city_name} · {when} в\u00a0{clock}{_seat_suffix(row, now)}",
                    "photo_url": b_photo_url(variants.get("card")),
                    "display_tone": bool(row.get("display_tone")),
                    "when": when,
                    "time": clock,
                    "distance": _km(float(row["distance_km"] or 0)),
                    "distance_km": float(row["distance_km"] or 0),
                }
            )
        if out:
            return out

    rows = (
        (
            await session.execute(
                _NEARBY_SQL,
                {**params, "max_km": NEARBY_CITY_MAX_KM},
            )
        )
        .mappings()
        .all()
    )
    out = []
    for row in rows:
        when = _nearby_when(_as_date(row.get("local_date")), today, horizon_days=horizon)
        if when is None:
            continue
        variants = _photo_variants(row.get("photo_variants"))
        out.append(
            {
                "kind": "city",
                "name": str(row["name"]),
                "photo_url": b_photo_url(variants.get("card")),
                "display_tone": bool(row.get("display_tone")),
                "rink_count": int(row["rink_count"] or 0),
                "when": when,
                "time": _clock(row.get("starts_at_local")),
                "distance": _km(float(row["distance_km"] or 0)),
            }
        )
    return out


async def load_nearby_same_city_arenas(
    session: AsyncSession,
    *,
    city_id: int,
    arena_id: int,
    origin: tuple[float, float],
    today: date,
    now: datetime,
) -> list[dict[str, Any]]:
    """Другие катки того же города с сеансом сегодня/завтра — для страницы места."""
    from src.application.place_links import place_path

    tz = ZoneInfo(DEFAULT_TIMEZONE)
    start = datetime(today.year, today.month, today.day, tzinfo=tz)
    rows = (
        (
            await session.execute(
                _NEARBY_ARENAS_SQL,
                {
                    "city_id": city_id,
                    "arena_id": arena_id,
                    "olat": origin[0],
                    "olon": origin[1],
                    "win_to": start + timedelta(days=2),
                    "now": now,
                    **public_scope_params(),
                },
            )
        )
        .mappings()
        .all()
    )
    out: list[dict[str, Any]] = []
    for row in rows:
        when = _nearby_when(_as_date(row.get("local_date")), today)
        if when is None:
            continue
        variants = _photo_variants(row.get("photo_variants"))
        clock = _clock(row.get("starts_at_local"))
        out.append(
            {
                "kind": "arena",
                "name": str(row["name"]),
                "href": place_path(city_name=str(row["city_name"] or ""), slug=str(row["slug"] or "")),
                "line": f"{when} в\u00a0{clock}{_seat_suffix(row, now)}",
                "photo_url": b_photo_url(variants.get("card")),
                "display_tone": bool(row.get("display_tone")),
                "when": when,
                "time": clock,
                "distance": _km(float(row["distance_km"] or 0)),
            }
        )
    return out


