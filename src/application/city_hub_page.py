"""
Страница города ``/c/{город}`` без параметров — маршрутизатор потребностей (TASK-224).

Главная выбирает город; эта страница отвечает на вопрос «что нужно?» одним тапом:
плитка = потребность («Покататься», «С клюшкой», «Заточка», «Магазины»,
«Тренеры»), под плиткой — живая строка и быстрые окна времени («Сегодня 3 · Завтра 24 ·
Сб–Вс 27»). Плитка без данных не показывается. Любой параметр (``?t=``, ``?w=``,
``?kind=``, ``?seg=``, ``?svc=``, ``?page=``) — это уже список (``selection_page``).

Макет: design/prototypes/2026-10-09-city-router-home.html, экран 1.
"""

from __future__ import annotations

import html as html_lib
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.arena_profile import has_known_hours, intervals_for_weekday, normalize_hhmm
from src.application.arena_public_use_cases import (
    STATUS_ACTIVE,
    _CURRENT_SESSION_SQL,
    _NOT_HOCKEY_CENTER_SQL,
    _OHM_SESSION_SQL,
    _is_hockey_center,
    _schedule_freshness,
    city_hockey_center_count,
)
from src.application.catalog_home_page import _USER_UPCOMING_SQL, _session_card
from src.application.city_hub_seo import is_seo_rich
from src.application.city_place_counts import (
    city_hub_place_groups,
    city_place_counts_from_places,
    city_place_inventory_line,
)
from src.application.ice_city_day import (
    DEFAULT_TIMEZONE,
    ICE_CITY_DAY_FROM_SQL,
    ICE_CITY_DAY_SESSION_WHERE_SQL,
    city_slug,
    format_price_minor,
    human_date,
    plural_ru,
)
from src.application.ice_time_windows import (
    home_default_when_key,
    home_picker_dates,
    is_hub_day_key,
    parse_hub_window,
    resolve_hub_window,
    resolve_window,
)
from src.application.when_calendar import render_calendar
from src.application.place_links import (
    catalog_start_param,
    follow_start_param,
    join_public_origin,
    place_path,
    place_query,
    public_telegram_cta_url,
)
from src.shared.catalog_sharpening import row_in_sharpening_section
from src.shared.catalog_visibility import CATALOG_LISTED_SQL
from src.shared.city_locative import city_locative
from src.shared.currency import currency_label_ru
from src.application.style_b import b_photo_url
from src.shared.copy_ru import t
from src.application.site_learn_block import TITLE as LEARN_TITLE, render_learn_block
from src.application.site_trainer_catalog import _money, _n_trainers
from src.shared.html_template import fill_placeholders, html_lang_for_country, json_for_script
from src.application.city_style_b import (
    VARIANT_ONE,
    VARIANT_PHONE,
    choose_city_variant,
    load_nearby,
    nearby_section_html,
    city_origin,
    load_week,
    money_range,
    money_range_body,
    price_sentence,
    week_days,
)
from src.shared.phone_guard import is_valid_public_phone, tel_href
from src.shared.public_display import (
    format_clock,
    format_phone_display,
    format_public_name,
    format_street_address,
)
from src.shared.ice_discovery_scope import PUBLIC_ARENA_VISIBLE_SQL, public_scope_params
from src.shared.specialist_roles import specialist_role_display
from src.shared.venue_types import VENUE_TYPE_ICE, VENUE_TYPE_OUTDOOR, VENUE_TYPE_SHOP

_TEMPLATE_PATH = Path(__file__).resolve().parents[2] / "static" / "share" / "place.html"

_UPCOMING_DAYS = 7
_UPCOMING_LIMIT = 3
_UPCOMING_FETCH = 24
_RIBBON_FETCH = 600  # TASK-425: лента по каткам считает «ещё N сеансов» по всем сеансам окна
_RIBBON_LIMIT = 12
_WINDOW_KEYS = ("today", "tomorrow", "weekend")
# Окна, в которых открывается хаб (``/c/{город}?w=…``, PDEC-026). Остальные ``w`` — список.
HUB_WINDOW_KEYS = _WINDOW_KEYS
_SOON_MINUTES = 60

_WEEK_COMPARISON_SQL = text(
    f"""
    SELECT DISTINCT ON (a.id)
           a.id AS arena_id, s.local_date, s.starts_at_local,
           s.price_adult_minor, s.price_child_minor, s.price_rental_minor, s.currency_code
    {ICE_CITY_DAY_FROM_SQL}
    WHERE a.city_id = :city_id AND s.local_date BETWEEN :first_day AND :last_day
      AND COALESCE(a.venue_type, 'ice') IN ('ice', 'outdoor')
      AND {_NOT_HOCKEY_CENTER_SQL}
      {ICE_CITY_DAY_SESSION_WHERE_SQL}
    ORDER BY a.id, s.starts_at_utc, s.id
    """
)

# TASK-435: цены массового катания по аренам и дням на неделю — те же сеансы и то же окно
# (picker_dates), что у списка «Катки на ближайшие 7 дней». Нулевая цена — не цена.
# В той же строке — свежесть расписания арены, те же поля, что у карточки места
# (``_ONE_ARENA_SQL``): строка таблицы цен проходит то же правило, что штамп «Проверено».
_CITY_PRICE_DAYS_SQL = text(
    f"""
    SELECT a.id AS arena_id, s.local_date,
           MIN(s.price_adult_minor) FILTER (WHERE s.price_adult_minor > 0)::int AS adult_lo,
           MAX(s.price_adult_minor) FILTER (WHERE s.price_adult_minor > 0)::int AS adult_hi,
           MIN(s.price_child_minor) FILTER (WHERE s.price_child_minor > 0)::int AS child_lo,
           MAX(s.price_child_minor) FILTER (WHERE s.price_child_minor > 0)::int AS child_hi,
           MIN(s.price_rental_minor) FILTER (WHERE s.price_rental_minor > 0)::int AS rental_lo,
           MAX(s.price_rental_minor) FILTER (WHERE s.price_rental_minor > 0)::int AS rental_hi,
           MIN(s.price_adult_minor + s.price_rental_minor)
               FILTER (WHERE s.price_adult_minor > 0 AND s.price_rental_minor > 0)::int AS with_rental_lo,
           MAX(s.price_adult_minor + s.price_rental_minor)
               FILTER (WHERE s.price_adult_minor > 0 AND s.price_rental_minor > 0)::int AS with_rental_hi,
           MIN(s.currency_code) AS currency_code,
           (
               SELECT MAX(s.observed_at) FROM ice_sessions s
               WHERE s.arena_id = a.id AND {_CURRENT_SESSION_SQL}
           ) AS sessions_observed_at,
           COALESCE(ipj.is_enabled, false) AS ice_job_enabled,
           ipj.last_ok_at AS ice_last_ok_at,
           ipj.config AS ice_job_config,
           ipj.created_at AS ice_job_created_at
    {ICE_CITY_DAY_FROM_SQL}
    LEFT JOIN ice_parser_jobs ipj ON ipj.arena_id = a.id
    WHERE a.city_id = :city_id AND s.local_date BETWEEN :first_day AND :last_day
      AND COALESCE(a.venue_type, 'ice') IN ('ice', 'outdoor')
      AND {_NOT_HOCKEY_CENTER_SQL}
      {ICE_CITY_DAY_SESSION_WHERE_SQL}
    GROUP BY a.id, s.local_date, ipj.id
    """
)

# Сеансы города по окнам, по аренам и по виду (МК / ОХМ) — один запрос.
# «Все» — все будущие сеансы, как в счёте подборки (city_selection_session_counts): og-описание
# хаба и картинка /c/{город}/og.png должны называть одно число.
_WINDOW_COUNTS_SQL = text(
    f"""
    SELECT s.arena_id,
           (s.kind = 'hockey_practice') AS is_ohm,
           COUNT(*) FILTER (WHERE s.starts_at_utc >= :today_from AND s.starts_at_utc < :today_to)::int AS today_n,
           COUNT(*) FILTER (WHERE s.starts_at_utc >= :tomorrow_from AND s.starts_at_utc < :tomorrow_to)::int AS tomorrow_n,
           COUNT(*) FILTER (WHERE s.starts_at_utc >= :weekend_from AND s.starts_at_utc < :weekend_to)::int AS weekend_n,
           COUNT(*) FILTER (WHERE s.starts_at_utc >= :day_from AND s.starts_at_utc < :day_to)::int AS day_n,
           MIN(s.price_adult_minor) FILTER (WHERE s.price_adult_minor > 0 AND s.starts_at_utc >= :today_from AND s.starts_at_utc < :today_to)::int AS today_lo,
           MAX(s.price_adult_minor) FILTER (WHERE s.price_adult_minor > 0 AND s.starts_at_utc >= :today_from AND s.starts_at_utc < :today_to)::int AS today_hi,
           MIN(s.price_adult_minor) FILTER (WHERE s.price_adult_minor > 0 AND s.starts_at_utc >= :tomorrow_from AND s.starts_at_utc < :tomorrow_to)::int AS tomorrow_lo,
           MAX(s.price_adult_minor) FILTER (WHERE s.price_adult_minor > 0 AND s.starts_at_utc >= :tomorrow_from AND s.starts_at_utc < :tomorrow_to)::int AS tomorrow_hi,
           MIN(s.price_adult_minor) FILTER (WHERE s.price_adult_minor > 0 AND s.starts_at_utc >= :weekend_from AND s.starts_at_utc < :weekend_to)::int AS weekend_lo,
           MAX(s.price_adult_minor) FILTER (WHERE s.price_adult_minor > 0 AND s.starts_at_utc >= :weekend_from AND s.starts_at_utc < :weekend_to)::int AS weekend_hi,
           MIN(s.currency_code) AS cur,
           COUNT(*) FILTER (WHERE s.local_date = :pd0)::int AS pd0_n,
           COUNT(*) FILTER (WHERE s.local_date = :pd1)::int AS pd1_n,
           COUNT(*) FILTER (WHERE s.local_date = :pd2)::int AS pd2_n,
           COUNT(*) FILTER (WHERE s.local_date = :pd3)::int AS pd3_n,
           COUNT(*) FILTER (WHERE s.local_date = :pd4)::int AS pd4_n,
           COUNT(*) FILTER (WHERE s.local_date = :pd5)::int AS pd5_n,
           COUNT(*) FILTER (WHERE s.local_date = :pd6)::int AS pd6_n,
           COUNT(*)::int AS all_n
    FROM ice_sessions s
    JOIN arenas a ON a.id = s.arena_id
    LEFT JOIN arena_profiles p ON p.arena_id = a.id
    JOIN cities c ON c.id = a.city_id
    WHERE a.city_id = :city_id
      AND {PUBLIC_ARENA_VISIBLE_SQL}
      AND {_NOT_HOCKEY_CENTER_SQL}
      AND s.status = :st
      AND s.kind IN ('public_skate', 'open_ice', 'hockey_practice')
      AND s.starts_at_utc > :now
      AND (s.valid_until IS NULL OR s.valid_until >= :now)
    GROUP BY s.arena_id, (s.kind = 'hockey_practice')
    """
)

_NEXT_OHM_SQL = text(
    f"""
    SELECT a.id AS arena_id, a.name AS arena_name, p.slug AS arena_slug,
           s.id AS session_id, s.local_date, s.starts_at_local, s.price_adult_minor, s.currency_code,
           COALESCE(p.timezone, '{DEFAULT_TIMEZONE}') AS tz
    FROM ice_sessions s
    JOIN arenas a ON a.id = s.arena_id
    LEFT JOIN arena_profiles p ON p.arena_id = a.id
    JOIN cities c ON c.id = a.city_id
    WHERE a.city_id = :city_id
      AND {PUBLIC_ARENA_VISIBLE_SQL}
      AND {_NOT_HOCKEY_CENTER_SQL}
      AND {_OHM_SESSION_SQL}
    ORDER BY s.starts_at_utc, s.id
    LIMIT 1
    """
)

# Все публичные места города: тип, часы, услуги — для плиток «Заточка», «Магазины» и
# списка мест внизу (SEO и «мне нужен конкретный каток»).
_PLACES_SQL = text(
    f"""
    SELECT a.id, a.name, COALESCE(a.venue_type, 'ice') AS venue_type,
           a.latitude, a.longitude,
           a.is_active, a.is_confirmed, a.created_by_trainer_id,
           p.slug, a.address, p.opening_hours, p.amenities, p.phone, p.website_url,
           COALESCE(p.schedule_mode, 'auto') AS schedule_mode,
           p.season_start_month, p.season_end_month, p.status AS profile_status,
           c.country, c.is_active AS city_is_active,
           (
               SELECT m.width
               FROM media m
               WHERE m.owner_type = 'arena' AND m.owner_id = a.id AND m.status = 'published'
               ORDER BY m.sort_order, m.id
               LIMIT 1
           ) AS photo_width,
           (
               SELECT m.variants
               FROM media m
               WHERE m.owner_type = 'arena' AND m.owner_id = a.id AND m.status = 'published'
               ORDER BY m.sort_order, m.id
               LIMIT 1
           ) AS photo_variants,
           (
               SELECT COALESCE(m.display_tone, false)
               FROM media m
               WHERE m.owner_type = 'arena' AND m.owner_id = a.id AND m.status = 'published'
               ORDER BY m.sort_order, m.id
               LIMIT 1
           ) AS display_tone,
           EXISTS (
               SELECT 1 FROM media m
               WHERE m.owner_type = 'arena' AND m.owner_id = a.id AND m.status = 'published'
           ) AS has_photo,
           COALESCE(p.timezone, '{DEFAULT_TIMEZONE}') AS tz
    FROM arenas a
    LEFT JOIN arena_profiles p ON p.arena_id = a.id
    JOIN cities c ON c.id = a.city_id
    WHERE a.city_id = :city_id AND {PUBLIC_ARENA_VISIBLE_SQL}
    ORDER BY a.name, a.id
    """
)

_TRAINERS_SQL = text(
    f"""
    SELECT p.specialist_role, COUNT(DISTINCT t.id)::int AS n
    FROM trainers t
    JOIN trainer_cities tc ON tc.trainer_id = t.id
    LEFT JOIN trainer_profiles p ON p.trainer_id = t.id
    WHERE tc.city_id = :city_id AND {CATALOG_LISTED_SQL}
    GROUP BY p.specialist_role
    ORDER BY n DESC, p.specialist_role
    """
)


async def _city_for_you(session: AsyncSession, city_id: int, *, now: datetime) -> list[dict[str, Any]]:
    from src.application.city_picks import for_you

    return await for_you(session, city_id, now=now)


def _esc(value: Any) -> str:
    return html_lib.escape(str(value if value is not None else ""), quote=True)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _as_mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _window_bounds(now: datetime, day_key: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in _WINDOW_KEYS:
        tw = resolve_window(key, now)
        assert tw is not None
        out[f"{key}_from"] = tw.starts_at
        out[f"{key}_to"] = tw.ends_at
    # TASK-337: конкретный день — пятое окно; без дня диапазон пуст и ничего не считает.
    day = resolve_hub_window(day_key, now) if day_key else None
    out["day_from"], out["day_to"] = (day.starts_at, day.ends_at) if day else (now, now)
    # Числа для листа календаря — теми же строками, что остальные счётчики хаба (бюджет запросов).
    for i, picker_day in enumerate(home_picker_dates(now)):
        out[f"pd{i}"] = picker_day
    return out


def _hhmm_in(hhmm: str, open_: str, close: str) -> bool:
    if close > open_:
        return open_ <= hhmm < close
    return hhmm >= open_ or hhmm < close


def open_state(opening_hours: Mapping[str, Any] | None, *, now: datetime, tz_name: str) -> dict[str, Any]:
    """``{"state": open|soon|closed|unknown, "close": "HH:MM"|None}`` по местному времени места."""
    hours = opening_hours if isinstance(opening_hours, Mapping) else {}
    if not has_known_hours(hours):
        return {"state": "unknown", "close": None}
    try:
        tz = ZoneInfo(tz_name)
    except Exception:  # noqa: BLE001
        tz = ZoneInfo(DEFAULT_TIMEZONE)
    local = now.astimezone(tz)
    hhmm = local.strftime("%H:%M")
    for open_, close in intervals_for_weekday(hours, local.weekday()):
        if _hhmm_in(hhmm, open_, close):
            close_norm = normalize_hhmm(close) or close
            ch, cm = int(close_norm[:2]), int(close_norm[3:5])
            minutes_left = (ch * 60 + cm) - (local.hour * 60 + local.minute)
            if minutes_left < 0:
                minutes_left += 24 * 60
            return {"state": "soon" if minutes_left <= _SOON_MINUTES else "open", "close": close_norm}
    return {"state": "closed", "close": None}


def _is_rink(venue_type: str) -> bool:
    return venue_type in (VENUE_TYPE_ICE, VENUE_TYPE_OUTDOOR)


def hot_window_key(counts: Mapping[str, int], *, now: datetime) -> str | None:
    """Какое окно подсветить: правило главной (пн–чт и пт до 15:00 — «сегодня», с пятницы
    15:00 и в выходные — «Сб–Вс», поздно вечером — «завтра»), если там есть сеансы;
    иначе первое непустое по порядку «сегодня → завтра → выходные»."""
    preferred = home_default_when_key(now)
    if preferred not in _WINDOW_KEYS:
        preferred = "today"
    order = [preferred] + [k for k in _WINDOW_KEYS if k != preferred]
    for key in order:
        if int(counts.get(key) or 0) > 0:
            return key
    return None


async def _city_matches(session: AsyncSession, *, city_id: int, city_name: str, now: datetime) -> dict[str, Any] | None:
    from src.application import site_matches

    if not site_matches.site_enabled():
        return None
    return await site_matches.city_feed(session, city_name=city_name, city_id=city_id, now=now)


_PRICE_FIELDS = ("adult", "child", "rental", "with_rental")
# Блок «Цены на массовое катание» — только когда сравнивать есть что: от двух арен с ценой.
PRICE_TABLE_MIN_ARENAS = 2


async def _load_arena_prices(
    session: AsyncSession, *, city_id: int, days: list[date], now: datetime, scope: Mapping[str, Any]
) -> dict[int, dict[str, Any]]:
    """{arena_id: {"currency_code", "days": {date: {"adult": (lo, hi), ...}}}} на неделю ``days``."""
    rows = await session.execute(
        _CITY_PRICE_DAYS_SQL,
        {**scope, "city_id": city_id, "now": now, "st": STATUS_ACTIVE, "first_day": days[0], "last_day": days[-1]},
    )
    out: dict[int, dict[str, Any]] = {}
    for row in rows.mappings():
        arena = out.setdefault(int(row["arena_id"]), {"currency_code": None, "days": {}, "freshness_row": dict(row)})
        arena["currency_code"] = arena["currency_code"] or row.get("currency_code")
        arena["days"][row["local_date"]] = {
            key: (row[f"{key}_lo"], row[f"{key}_hi"]) for key in _PRICE_FIELDS if row.get(f"{key}_lo") is not None
        }
    return out


def arena_price_ranges(prices: Mapping[str, Any] | None, day: date | None = None) -> dict[str, list[int]]:
    """Цены арены за неделю (или за один день ``day``): {"adult": [lo, hi], ...}; нет цены — нет ключа."""
    out: dict[str, list[int]] = {}
    if not isinstance(prices, Mapping):
        return out
    for local_date, bounds in (prices.get("days") or {}).items():
        if day is not None and local_date != day:
            continue
        for key, (lo, hi) in bounds.items():
            out.setdefault(key, []).extend((int(lo), int(hi)))
    return out


def _price_table(
    *,
    places: list[Mapping[str, Any]],
    arena_prices: Mapping[int, Mapping[str, Any]],
    now: datetime,
) -> dict[str, Any] | None:
    """Таблица цен хаба (TASK-435): арены с ценой и свежим расписанием, по названию.

    Свежесть — то же правило, что штамп «Проверено» на карточке места (``proof_stamp``):
    несвежие цены не подписываем и не показываем. «Проверено» блока — самая ранняя сверка
    среди строк. Меньше ``PRICE_TABLE_MIN_ARENAS`` строк — блока нет (``None``).
    """
    from src.application.rink_brief import proof_stamp

    priced = {
        p["id"]: p
        for p in places
        if p.get("slug") and _is_rink(str(p.get("venue_type") or "ice")) and not _is_hockey_center(p)
        and any(k in arena_price_ranges(arena_prices.get(p["id"])) for k in ("adult", "child", "rental"))
    }
    if len(priced) < PRICE_TABLE_MIN_ARENAS:
        return None
    rows: list[dict[str, Any]] = []
    for arena_id, place in priced.items():
        prices = arena_prices[arena_id]
        freshness = _schedule_freshness(prices["freshness_row"], now=now)
        stamp = proof_stamp(freshness, now=now)
        if stamp is None:
            continue
        rows.append(
            {
                "arena_id": place["id"],
                "name": format_public_name(str(place["name"])),
                "slug": str(place["slug"]),
                "currency_code": str(prices.get("currency_code") or "BYN"),
                "ranges": arena_price_ranges(prices),
                "observed_at": freshness["schedule_observed_at"],
                "day_label": stamp.day_label,
            }
        )
    if len(rows) < PRICE_TABLE_MIN_ARENAS:
        return None
    rows.sort(key=lambda r: r["name"].casefold())
    earliest = min(rows, key=lambda r: datetime.fromisoformat(str(r["observed_at"])))
    return {"rows": rows, "checked": earliest["day_label"]}


async def load_city_hub_view(
    session: AsyncSession,
    *,
    city: Mapping[str, Any],
    now: datetime | None = None,
    window: str | None = None,
    seo_text: bool = False,
) -> dict[str, Any]:
    """Вид хаба города.

    ``window`` (PDEC-026, TASK-337): ``today|tomorrow|weekend`` или дата ``YYYY-MM-DD`` — хаб открыт
    в этом окне, ``auto`` — в окне
    по правилу главной, ``None`` — без окна (хаб Mini App): «Ближайший лёд» — на неделю вперёд.
    """
    now = _aware(now or datetime.now(timezone.utc))
    city_id = int(city["id"])
    city_name = str(city["name"])
    scope = public_scope_params()
    any_day = window == "any"  # TASK-337: «Любой день» — хаб без окна, «Ближайший лёд» на неделю
    if any_day:
        window = None
    day_key = window if is_hub_day_key(window) and parse_hub_window(window, now) == window else None
    if is_hub_day_key(window) and day_key is None:
        window = parse_hub_window(window, now)  # «сегодня»/«завтра» датой или дата вне недели

    count_rows = (
        (
            await session.execute(
                _WINDOW_COUNTS_SQL,
                {
                    "city_id": city_id,
                    "now": now,
                    "st": STATUS_ACTIVE,
                    **_window_bounds(now, day_key),
                    **scope,
                },
            )
        )
        .mappings()
        .all()
    )

    skate = {k: 0 for k in (*_WINDOW_KEYS, "day", "all")}
    ohm = {k: 0 for k in (*_WINDOW_KEYS, "day", "all")}
    skate_arenas: set[int] = set()
    ohm_arenas: set[int] = set()
    skate_by_arena: dict[int, int] = {}
    skate_window_arenas: dict[str, set[int]] = {k: set() for k in _WINDOW_KEYS}
    skate_window_prices: dict[str, dict[str, Any]] = {k: {"lo": [], "hi": [], "cur": None} for k in _WINDOW_KEYS}
    picker_dates = home_picker_dates(now)
    day_counts: dict[date, int] = {d: 0 for d in picker_dates}
    for row in count_rows:
        if not row.get("is_ohm"):
            for i, picker_day in enumerate(picker_dates):
                day_counts[picker_day] += int(row.get(f"pd{i}_n") or 0)
        aid = int(row["arena_id"])
        target = ohm if row.get("is_ohm") else skate
        for key in (*_WINDOW_KEYS, "day", "all"):
            target[key] += int(row.get(f"{key}_n") or 0)
        if int(row.get("all_n") or 0) > 0:
            (ohm_arenas if row.get("is_ohm") else skate_arenas).add(aid)
            if not row.get("is_ohm"):
                for key in _WINDOW_KEYS:
                    if int(row.get(f"{key}_n") or 0) > 0:
                        skate_window_arenas[key].add(aid)
                    if row.get(f"{key}_lo"):
                        acc = skate_window_prices[key]
                        acc["lo"].append(int(row[f"{key}_lo"]))
                        acc["hi"].append(int(row[f"{key}_hi"]))
                        acc["cur"] = acc["cur"] or row.get("cur")
                skate_by_arena[aid] = skate_by_arena.get(aid, 0) + int(row.get("all_n") or 0)

    when_explicit = window in _WINDOW_KEYS or day_key is not None
    when = day_key or (window if when_explicit else (hot_window_key(skate, now=now) if window == "auto" else None))
    upcoming_from, upcoming_to = now, now + timedelta(days=_UPCOMING_DAYS)
    window_dates: tuple[date, date] | None = None
    if when:
        tw = resolve_hub_window(when, now)
        assert tw is not None
        upcoming_from, upcoming_to = max(now, tw.starts_at), tw.ends_at
        local_tz = ZoneInfo(DEFAULT_TIMEZONE)
        window_dates = (
            tw.starts_at.astimezone(local_tz).date(),
            (tw.ends_at - timedelta(microseconds=1)).astimezone(local_tz).date(),
        )

    rink_ribbon = bool(seo_text) and is_seo_rich(city_slug(city_name))
    upcoming_rows = (
        (
            await session.execute(
                _USER_UPCOMING_SQL,
                {
                    "user_city_id": city_id,
                    "starts_at": upcoming_from,
                    "ends_at": upcoming_to,
                    "now": now,
                    "st": STATUS_ACTIVE,
                    "lim": _RIBBON_FETCH if rink_ribbon else _UPCOMING_FETCH,
                    **scope,
                },
            )
        )
        .mappings()
        .all()
    )
    # Три ближайших — по разным каткам: три сеанса одного ТЦ подряд ничего не говорят о городе.
    upcoming: list[dict[str, Any]] = []
    seen_arenas: set[str] = set()
    ribbon_extra: dict[str, int] = {}
    for row in upcoming_rows:
        key = str(row.get("arena_slug") or row.get("arena_name") or "")
        if key in seen_arenas:
            ribbon_extra[key] = ribbon_extra.get(key, 0) + 1
            continue
        seen_arenas.add(key)
        if len(upcoming) >= (_RIBBON_LIMIT if rink_ribbon else _UPCOMING_LIMIT):
            if not rink_ribbon:
                break
            continue
        card = _session_card(row, now=now)
        card["_ribbon_key"] = key
        upcoming.append(card)
    if rink_ribbon:
        # Плитка = каток: бейдж — ближайший сеанс, «ещё N» — остальные сеансы окна.
        for card in upcoming:
            card["more_sessions"] = ribbon_extra.get(card.pop("_ribbon_key"), 0)

    next_ohm = None
    if ohm["all"]:
        row = (
            (
                await session.execute(
                    _NEXT_OHM_SQL,
                    {"city_id": city_id, "now": now, "st": STATUS_ACTIVE, **scope},
                )
            )
            .mappings()
            .first()
        )
        if row:
            next_ohm = dict(row)

    place_rows = (await session.execute(_PLACES_SQL, {"city_id": city_id, **scope})).mappings().all()
    places: list[dict[str, Any]] = []
    sharpening_month = now.astimezone(ZoneInfo(DEFAULT_TIMEZONE)).month
    for row in place_rows:
        hours = _as_mapping(row.get("opening_hours"))
        state = open_state(hours, now=now, tz_name=str(row.get("tz") or DEFAULT_TIMEZONE))
        raw_variants = row.get("photo_variants")
        if isinstance(raw_variants, str):
            raw_variants = json.loads(raw_variants)
        variants = _as_mapping(raw_variants)
        amenities = row.get("amenities")
        if isinstance(amenities, str):
            amenities = json.loads(amenities)
        places.append(
            {
                "id": int(row["id"]),
                "name": str(row["name"]),
                "slug": str(row.get("slug") or ""),
                "venue_type": str(row.get("venue_type") or "ice"),
                "address": str(row.get("address") or ""),
                "latitude": row.get("latitude"),
                "longitude": row.get("longitude"),
                "phone": str(row.get("phone") or ""),
                "website_url": str(row.get("website_url") or ""),
                "schedule_mode": str(row.get("schedule_mode") or "auto"),
                "amenities": amenities if isinstance(amenities, Mapping) else {},
                "photo_url": b_photo_url(variants.get("card")),
                "photo_hero": b_photo_url(variants.get("hero") or variants.get("card")),
                "photo_variants": dict(variants),
                "photo_width": int(row.get("photo_width") or 0),
                "display_tone": bool(row.get("display_tone")),
                "in_sharpening": row_in_sharpening_section(row, month=sharpening_month),
                "open_state": state["state"],
                "open_close": state["close"],
                "has_phone": bool(str(row.get("phone") or "").strip()),
            }
        )
    inventory = city_place_counts_from_places(places)
    rinks = [p for p in places if _is_rink(p["venue_type"])]
    shops = [p for p in places if p["venue_type"] == VENUE_TYPE_SHOP]
    service_places = [p for p in places if p["in_sharpening"]]

    center_count = await city_hockey_center_count(session, city_id=city_id)
    trainer_rows = (await session.execute(_TRAINERS_SQL, {"city_id": city_id})).mappings().all()
    trainer_count = sum(int(r["n"] or 0) for r in trainer_rows)
    roles: list[str] = []
    for r in trainer_rows:
        label = specialist_role_display(str(r.get("specialist_role") or "")).strip()
        if label and label.lower() not in [x.lower() for x in roles]:
            roles.append(label.lower())

    tz = ZoneInfo(DEFAULT_TIMEZONE)
    local_now = now.astimezone(tz)
    variant = choose_city_variant(places)
    week_comparison = {}
    if rink_ribbon and rinks and variant not in (VARIANT_ONE, VARIANT_PHONE):
        rows = await session.execute(
            _WEEK_COMPARISON_SQL,
            {
                **scope,
                "city_id": city_id,
                "now": now,
                "st": STATUS_ACTIVE,
                "first_day": picker_dates[0],
                "last_day": picker_dates[-1],
            },
        )
        week_comparison = {int(row["arena_id"]): row for row in rows.mappings()}
    arena_prices: dict[int, dict[str, Any]] = {}
    price_table: dict[str, Any] | None = None
    if rinks and variant not in (VARIANT_ONE, VARIANT_PHONE):
        arena_prices = await _load_arena_prices(session, city_id=city_id, days=picker_dates, now=now, scope=scope)
        price_table = _price_table(places=places, arena_prices=arena_prices, now=now)
    week_rows: list[dict[str, Any]] = []
    one_rink_place_view: dict[str, Any] | None = None
    nearby: list[dict[str, Any]] = []
    if variant == VARIANT_ONE:
        rink = next(p for p in places if p["venue_type"] in ("ice", "outdoor"))
        if rink.get("slug"):
            from src.application.place_page import load_place_view

            one_rink_place_view = await load_place_view(
                session,
                str(rink["slug"]),
                city_id=city_id,
                now=now,
            )
            if one_rink_place_view is not None and when_explicit and window_dates:
                # Полоса дней открывается на первом дне окна с сеансами, а не на сегодня.
                one_rink_place_view = {**one_rink_place_view, "prefer_dates": window_dates}
        if one_rink_place_view is None:
            week_rows = await load_week(session, arena_id=int(rink["id"]), today=local_now.date(), now=now)
    origin = city_origin(places)
    if variant in (VARIANT_ONE, VARIANT_PHONE) and origin is not None:
        nearby = await load_nearby(
            session, city_id=city_id, origin=origin, today=local_now.date(), now=now
        )
    selected_day = date.fromisoformat(day_key) if day_key else None
    return {
        "city": dict(city),
        "slug": city_slug(city_name),
        "selected_day": selected_day,
        "any_day": any_day,
        "day_counts": day_counts,
        "now": now,
        "local_now": local_now,
        "today": local_now.date(),
        "place_count": inventory.total,
        "rink_count": inventory.rinks,
        "shop_count": inventory.shops,
        "other_place_count": inventory.other,
        "city_place_counts": inventory.as_dict(),
        "service_count": len(service_places),
        "skate_counts": skate,
        "skate_by_arena": skate_by_arena,
        "skate_window_arena_counts": {k: len(v) for k, v in skate_window_arenas.items()},
        "skate_window_prices": {
            k: {"lo": min(v["lo"]) if v["lo"] else None, "hi": max(v["hi"]) if v["hi"] else None, "cur": v["cur"]}
            for k, v in skate_window_prices.items()
        },
        "ohm_counts": ohm,
        "skate_arena_count": len(skate_arenas),
        "ohm_arena_count": len(ohm_arenas),
        "center_count": center_count,
        "upcoming": upcoming,
        "next_ohm": next_ohm,
        "places": places,
        "for_you": await _city_for_you(session, city_id, now=now),
        "service_open": [p for p in service_places if p["open_state"] in ("open", "soon")],
        "shops_open": [p for p in shops if p["open_state"] in ("open", "soon")],
        "trainer_count": trainer_count,
        "trainer_roles": roles[:3],
        "hot_skate": when if when_explicit else hot_window_key(skate, now=now),
        "when": when,
        "when_explicit": when_explicit,
        "hot_ohm": hot_window_key(ohm, now=now),
        "variant": variant,
        "week_rows": week_rows,
        "week_comparison": week_comparison,
        "arena_prices": arena_prices,
        "price_table": price_table,
        "one_rink_place_view": one_rink_place_view,
        "nearby": nearby,
        # TASK-347: хоккей города на 7 дней; нет матчей или флаг выключен — None, блоков нет.
        "matches": await _city_matches(session, city_id=city_id, city_name=city_name, now=now),
        "winter": await _winter_summary(session, city_id, now=now, include_catalog_schedule=seo_text),
    }


async def _winter_summary(
    session: AsyncSession, city_id: int, *, now: datetime, include_catalog_schedule: bool = False,
) -> dict[str, int] | None:
    """Плитка «Зимой» (TASK-343): только при включённом флаге и если в городе есть показываемые точки."""
    from src.shared.config import Settings

    if not Settings().seasonal_rinks_enabled:
        return None
    from src.application import winter_public

    summary = await winter_public.city_summary(session, city_id, now=now, include_catalog_schedule=include_catalog_schedule)
    return summary if summary["total"] > 0 else None


# ---------------------------------------------------------------------------
# Рендер
# ---------------------------------------------------------------------------


def _list_href(slug: str, **params: str | None) -> str:
    from urllib.parse import urlencode

    # Порядок как у selection_path: t, w, kind, seg, svc — одна и та же ссылка в хабе и в списке.
    order = ("t", "w", "kind", "seg", "svc")
    clean = {k: params[k] for k in order if params.get(k)}
    return f"/c/{slug}" + (("?" + urlencode(clean)) if clean else "")


def _session_when(card: Mapping[str, Any], *, today: date) -> tuple[str, str]:
    """(«22:15», «сегодня»/«завтра»/«сб, 11 окт»)."""
    starts = format_clock(str(card.get("starts_at_local") or ""))
    local_date = card.get("local_date")
    if isinstance(local_date, datetime):
        local_date = local_date.date()
    if not isinstance(local_date, date):
        return starts, ""
    rel = human_date(local_date, today=today)
    if rel in ("сегодня", "завтра"):
        return starts, rel
    wd = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")[local_date.weekday()]
    return starts, f"{wd}, {rel}"


def _tile_price_line(view: Mapping[str, Any], card: Mapping[str, Any], place: Mapping[str, Any]) -> str:
    """Плитка «Лёд сегодня»: цены арены за день сеанса диапазоном — «8,50–9 BYN · с прокатом 15–15,50 BYN».

    Цен арены за этот день нет в недельной выборке — строка ближайшего сеанса, как раньше.
    """
    local_date = card.get("local_date")
    if isinstance(local_date, datetime):
        local_date = local_date.date()
    prices = (view.get("arena_prices") or {}).get(place.get("id")) if place else None
    ranges = arena_price_ranges(prices, day=local_date) if isinstance(local_date, date) else {}
    if not ranges.get("adult"):
        return _price_bits(card)
    currency = str((prices or {}).get("currency_code") or card.get("currency_code") or "BYN")
    bits = [money_range(ranges["adult"], currency)]
    if ranges.get("with_rental"):
        bits.append(
            t("price.with_rental", total=money_range_body(ranges["with_rental"]), currency=currency_label_ru(currency))
        )
    return " · ".join(bits)


def _price_bits(card: Mapping[str, Any]) -> str:
    currency = str(card.get("currency_code") or "BYN")
    bits: list[str] = []
    adult = card.get("price_adult_minor")
    if adult is not None:
        bits.append(format_price_minor(int(adult), currency))
    child = card.get("price_child_minor")
    if child is not None:
        bits.append(f"дети {format_price_minor(int(child), currency).replace(' ' + currency, '')}")
    if card.get("price_with_rental"):
        bits.append(str(card["price_with_rental"]))
    return " · ".join(bits)


def city_hub_itemlist_rinks(view: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Места для JSON-LD ItemList: только катки (лёд и открытые), порядок по ближайшим сеансам.

    Магазины, сервисы, трассы — не катки, в списке с заголовком «Массовое катание…» им нечего
    делать. Сначала катки с будущими сеансами, больше сеансов — выше (ровно то, что ищет человек);
    при равенстве — по названию. Если сеансов нет нигде, список — все катки по названию.
    """
    by_arena = view.get("skate_by_arena") or {}
    rinks = [
        p
        for p in view.get("places") or []
        if p.get("slug") and _is_rink(str(p.get("venue_type") or "ice"))
    ]
    scheduled = [p for p in rinks if int(by_arena.get(p["id"]) or 0) > 0]
    pool = scheduled or rinks
    return sorted(pool, key=lambda p: (-int(by_arena.get(p["id"]) or 0), str(p["name"]).casefold()))


def city_hub_document_title(view: Mapping[str, Any]) -> str:
    """Вкладка, og и заголовок в выдаче.

    Есть массовое катание — заголовок совпадает с запросом, которым город ищут:
    «массовое катание минск», «каток минск расписание». Иначе — разделы страницы.
    """
    city_name = format_public_name(str(view["city"]["name"]))
    where = city_locative(str(view["city"]["name"]))
    brand = "Glide"
    # TASK-435: на хабе есть блок «Цены на массовое катание» — слово «цены» и в заголовке.
    priced = bool((view.get("price_table") or {}).get("rows"))
    if city_slug(city_name) == "minsk" and int(view.get("rink_count") or 0):
        if priced:
            return f"Катки Минска — массовое катание, расписание и цены | {brand}"
        return f"Катки Минска — массовое катание и расписание | {brand}"
    if where and int((view.get("skate_counts") or {}).get("all") or 0):
        if priced:
            return f"Массовое катание в {where} — расписание и цены катков | {brand}"
        return f"Массовое катание в {where} — расписание катков | {brand}"
    if int(view.get("rink_count") or 0) and where:
        if priced:
            return f"Катки в {where} — массовое катание, расписание и цены | {brand}"
        return f"Катки в {where} — массовое катание и расписание | {brand}"
    bits: list[str] = []
    if int(view.get("rink_count") or 0):
        bits.append("катки")
    if priced:
        bits.append("цены")
    if int(view.get("service_count") or 0):
        bits.append("заточка")
    if int((view.get("ohm_counts") or {}).get("all") or 0) or int(view.get("center_count") or 0):
        bits.append(t("chip.hockey").lower())
    tail = ", ".join(bits) if bits else "места"
    return f"{city_name} · {tail} | {brand}"


def city_hub_selection_preview_view(view: Mapping[str, Any]) -> dict[str, Any]:
    """Минимальный view подборки для og:description и ``?v=`` — без ``load_selection_view``."""
    raw = view.get("city_place_counts") or {}
    return {
        "city": view.get("city"),
        "venue": None,
        "when": None,
        "skating": True,
        "city_place_counts": raw,
        "session_count": int((view.get("skate_counts") or {}).get("all") or 0),
        "total": int(raw.get("total") or view.get("place_count") or 0),
        "items": [],
        "venue_type_facets": [],
    }


def city_hub_description(view: Mapping[str, Any]) -> str:
    """og:description — те же числа, что в share API подборки и на og.png."""
    raw = view.get("city_place_counts")
    if raw:
        from src.application.city_place_counts import CityPlaceCounts

        counts = CityPlaceCounts(
            total=int(raw.get("total") or 0),
            rinks=int(raw.get("rinks") or 0),
            shops=int(raw.get("shops") or 0),
            other=int(raw.get("other") or 0),
        )
    else:
        counts = city_place_counts_from_places(list(view.get("places") or []))
    sessions = int((view.get("skate_counts") or {}).get("all") or 0)
    return city_place_inventory_line(counts, sessions)


def city_hub_search_description(view: Mapping[str, Any]) -> str:
    """meta description для поисковика: фраза, которая не устаревает в его кэше.

    og:description остаётся счётом «N мест · M сеансов» — тем же, что в тексте шера.

    Счётчик сеансов меняется каждый час, а поисковик перечитывает страницу раз
    в несколько недель, поэтому здесь — что есть в городе, а не сколько сегодня:
    без «сегодня/завтра» и без порядка по живому расписанию. Катки — три самых давно заведённых (по id).
    """
    raw_city = str(view["city"]["name"])
    city_name = format_public_name(raw_city)
    where = city_locative(raw_city)
    in_city = f"в {where}" if where else city_name
    rinks = [p for p in view.get("places") or [] if _is_rink(str(p.get("venue_type") or "ice"))]
    sentences: list[str] = []
    if rinks:
        # Одно и то же в любой день: не зависит ни от сеансов сегодня, ни от порядка «по льду сейчас».
        if city_slug(raw_city) == "minsk":
            sentences.append("Где покататься на коньках в Минске: адреса катков, расписание массового катания и цены")
        else:
            sentences.append(f"Массовое катание {in_city}: расписание сеансов, цены и адреса")
        names = [format_public_name(str(p.get("name") or "")) for p in sorted(rinks, key=lambda p: int(p["id"]))[:3]]
        rest = len(rinks) - len(names)
        listed = ", ".join(names)
        if rest > 0:
            listed += f" и\u00a0ещё {rest}\u00a0{plural_ru(rest, 'каток', 'катка', 'катков')}"
        sentences.append(listed)
    # ОХМ — свой запрос («охм минск»): список ОХМ закрыт от индекса, поэтому слово
    # должно быть хотя бы в сниппете города.
    ohm_n = int(view.get("ohm_arena_count") or 0) if int((view.get("ohm_counts") or {}).get("all") or 0) else 0
    if ohm_n:
        sentences.append(
            f"Открытые тренировки с клюшкой (ОХМ) — на {ohm_n}\u00a0{plural_ru(ohm_n, 'катке', 'катках', 'катках')}"
        )
    service_n = int(view.get("service_count") or 0)
    if service_n:
        sentences.append(f"Заточка коньков — {service_n}\u00a0{plural_ru(service_n, 'место', 'места', 'мест')}")
    if not sentences:
        return city_hub_description(view)
    return ". ".join(sentences) + "."


def _breadcrumbs(view: Mapping[str, Any], canonical_url: str) -> str:
    from src.application.place_links import breadcrumb_script

    name = format_public_name(str(view["city"]["name"]))
    return breadcrumb_script(canonical_url, [("Glide", "/"), (name, canonical_url)])


def compose_city_hub_share(
    view: Mapping[str, Any], *, page_url: str, inventory_line: str | None = None
) -> dict[str, str]:
    from src.application.client_share_message import share_body_for_native_share_dialog

    city_name = str(view["city"]["name"])
    line = inventory_line if inventory_line is not None else city_hub_description(view)
    lines = [f"{city_name} · где покататься", line]
    # Картинка показывает удобный срез (обычно вечер). Текст не перечисляет
    # три ближайших слота — они не совпадают с тем, что на билете.
    today_n = int((view.get("skate_counts") or {}).get("today") or 0)
    if today_n:
        word = plural_ru(today_n, "сеанс", "сеанса", "сеансов")
        lines.append(f"Сегодня {today_n} {word} — удобные часы на карточке")
    lines.append("Полный список — по ссылке")
    text_value = page_url + "\n\n" + "\n".join(lines)
    return {
        "share_url": page_url,
        "share_text": text_value,
        "share_body": share_body_for_native_share_dialog(text_value, page_url),
    }


def _city_hub_footer_context(view: Mapping[str, Any]) -> str:
    """Подвал хаба: вся страна + вход «Предложить место» с этим городом (PDEC-028)."""
    links = ['<a href="/">Массовое катание по всей Беларуси</a>']
    return '<div class="elsewhere">' + "".join(links) + "</div>"


def _city_hub_site_footer(*, trainers_href: str, telegram_href: str | None, context_html: str = "") -> str:
    from src.application.public_site_footer import render_site_footer_html

    return render_site_footer_html(
        trainers_href=trainers_href,
        context_html=context_html,
        telegram_href=telegram_href,
    )


def _matches_head(view: Mapping[str, Any]) -> str:
    if not view.get("matches"):
        return ""
    from src.application.site_matches_page import head_extra

    return head_extra()


def _city_glide_track_html(view: Mapping[str, Any]) -> str:
    from src.application.empty_state_telemetry import city_track_context, glide_track_boot_html

    return glide_track_boot_html(city_track_context(view))


def render_city_hub_page(
    view: Mapping[str, Any],
    *,
    canonical_url: str,
    og_image_url: str,
    cta_url: str | None,
    share: Mapping[str, str],
    story_image_url: str | None = None,
    base_url: str = "",
    trainers_href: str | None = None,
    og_description: str | None = None,
) -> str:
    city = view["city"]
    city_name = str(city["name"])
    city_id = int(city["id"])
    title = city_hub_document_title(view)
    description = og_description if og_description is not None else city_hub_description(view)
    coach_href = trainers_href
    if coach_href is None:
        coach_href = public_telegram_cta_url(
            base_url,
            start_param=catalog_start_param(city_id, intent="coach"),
            surface="selection_page",
            city_id=city_id,
        )
    body = _b_body(
        view,
        base_url=base_url,
        cta_url=cta_url,
        share=share,
        story_image_url=story_image_url or og_image_url,
        coach_href=coach_href or "",
    )
    from src.application.catalog_list_share import catalog_list_share_tail
    from src.application.public_web_cta import phone_beacon_script

    body += phone_beacon_script(body)
    has_share_pick = int(view.get("rink_count") or 0) > 0
    need_share_js = bool(view.get("upcoming")) or has_share_pick
    share_tail = catalog_list_share_tail(scripts=need_share_js, css=has_share_pick)
    # TASK-278: «Открыть в Telegram» — плашкой внизу экрана; кнопки в блоке «Поделиться» больше нет.
    share_tail["__PLACE_SHARE_BAR__"] = ""
    elements = []
    for p in city_hub_itemlist_rinks(view):
        path = place_path(city_name=city_name, slug=p["slug"])
        elements.append(
            {
                "@type": "ListItem",
                "position": len(elements) + 1,
                "name": format_public_name(str(p["name"])),
                "url": join_public_origin(canonical_url, path),
            }
        )
    ld = json_for_script(
        {
            "@context": "https://schema.org",
            "@type": "ItemList",
            "name": city_hub_document_title(view).split(" | ", 1)[0],
            "itemListElement": elements,
        }
    )
    from src.application.public_analytics import public_analytics_head_html_from_settings
    from src.application.public_web_cta import public_page_view_beacon_script
    from src.application.style_b import COMPONENTS_VERSION, STYLE_VERSION, TOKENS_VERSION, public_fonts_head_html
    from src.shared.glide_city_cookie import glide_city_pin_script

    lang, og_locale = html_lang_for_country(str(city.get("country") or ""))
    page = _B_TEMPLATE_PATH.read_text(encoding="utf-8")
    return fill_placeholders(
        page,
        {
            "__OG_TITLE__": _esc(title),
            "__OG_DESCRIPTION__": _esc(description),
            "__DESCRIPTION__": _esc(city_hub_search_description(view)),
            "__CANONICAL__": _esc(canonical_url),
            "__OG_URL__": _esc(share["share_url"]),
            "__OG_IMAGE__": _esc(og_image_url),
            "__LANG__": lang,
            "__OG_LOCALE__": og_locale,
            # Хаб в окне (?w=) — вариант той же страницы: канон на голый город, в индекс не идёт.
            "__ROBOTS__": "noindex, follow" if view.get("when_explicit") or view.get("any_day") else "index, follow",
            "__HEAD_EXTRA__": _matches_head(view),
            "__JSONLD__": ld,
            "__PUBLIC_FONTS_HEAD__": public_fonts_head_html(),
            "__PUBLIC_ANALYTICS_HEAD__": public_analytics_head_html_from_settings(),
            "__TOKENS_V__": TOKENS_VERSION,
            "__STYLE_V__": STYLE_VERSION,
            "__COMPONENTS_V__": COMPONENTS_VERSION,
            "__SITE_FOOTER__": _city_hub_site_footer(
                trainers_href=trainers_href or "/trainers",
                context_html=_city_hub_footer_context(view),
                telegram_href=cta_url,
            ),
            "__BODY__": body + _breadcrumbs(view, canonical_url),
            "__PAGE_VIEW_BEACON__": public_page_view_beacon_script(
                surface="selection_page",
                city_id=int(city["id"]),
            ),
            "__GLIDE_TRACK__": _city_glide_track_html(view),
            "__GLIDE_CITY_PIN__": glide_city_pin_script(city_slug(city_name)),
            **share_tail,
        },
    )


# ── TASK-246 · стиль B «Лёд и свет» (доски «B · Лёд и свет», «B · Кобрин», «B · Жлобин») ─────

_B_TEMPLATE_PATH = Path(__file__).resolve().parents[2] / "static" / "share" / "b.html"
_WEEKDAYS_FULL = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")
_MONTHS_GEN = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)


def _b_today_kicker(view: Mapping[str, Any]) -> str:
    d = view["today"]
    return f"{_WEEKDAYS_FULL[d.weekday()]}, {d.day} {_MONTHS_GEN[d.month - 1]}"


_WHEN_PHRASE = {"today": "сегодня", "tomorrow": "завтра", "weekend": "в выходные"}
_WEEKDAY_ACC = ("в понедельник", "во вторник", "в среду", "в четверг", "в пятницу", "в субботу", "в воскресенье")


def _when_phrase(when: str | None) -> str | None:
    """«сегодня», «в выходные», «в субботу, 31 октября» — для заголовков хаба в окне."""
    if when in _WHEN_PHRASE:
        return _WHEN_PHRASE[when]
    if is_hub_day_key(when):
        d = date.fromisoformat(str(when))
        return f"{_WEEKDAY_ACC[d.weekday()]}, {d.day} {_MONTHS_GEN[d.month - 1]}"
    return None


def _when_count(view: Mapping[str, Any], when: str) -> int:
    return int(view["skate_counts"].get("day" if is_hub_day_key(when) else when) or 0)


def _b_window_line(view: Mapping[str, Any]) -> str:
    """Строка героя для хаба, открытого в окне с главной: «В выходные — 2 сеанса»."""
    when = str(view.get("when") or "")
    n = _when_count(view, when)
    phrase = _when_phrase(when) or ""
    head = phrase[:1].upper() + phrase[1:]
    if not n:
        return f"{head} сеансов нет"
    return f"{head} — {n} {plural_ru(n, 'сеанс', 'сеанса', 'сеансов')}"


def _day_label(d: date) -> str:
    from src.application.when_calendar import day_chip_label

    return day_chip_label(d)


def _day_key_for(d: date, now: datetime) -> str:
    return parse_hub_window(d.isoformat(), now) or d.isoformat()


def _b_when_switch(view: Mapping[str, Any]) -> str:
    """«Сегодня · Завтра · В выходные» + календарь дня — та же полоса, что на главной (PDEC-026, TASK-337)."""
    when = view.get("when")
    slug = str(view["slug"])
    links = "\n".join(
        f'<a href="{_esc(_list_href(slug, w=key))}"' + (' aria-current="true"' if key == when else "") + f">{_esc(label)}</a>"
        for key, label in (("today", t("when.today")), ("tomorrow", t("when.tomorrow")), ("weekend", t("when.weekend")))
    )
    index = _WINDOW_KEYS.index(when) if when in _WINDOW_KEYS else None
    thumb = "" if index is None else '<span class="b-when__thumb" aria-hidden="true"></span>'
    now = view["now"]
    button, sheet = render_calendar(
        now=now,
        counts=view.get("day_counts") or {},
        selected=view.get("selected_day"),
        href_for=lambda d: _list_href(slug, w=_day_key_for(d, now)),
        any_href=_list_href(slug, w="any"),
        any_selected=bool(view.get("any_day")),
    )
    return (
        f'<div class="b-sec b-sec--when" data-nosnippet><div class="b-whenrow"><nav class="b-when vt-when-strip" '
        f'style="--when-i: {index or 0}" aria-label="Когда">{thumb}{links}</nav>{button}</div>{sheet}</div>'
    )


def _b_counts_line(view: Mapping[str, Any]) -> str:
    if view.get("when_explicit"):
        return _b_window_line(view)
    today_n = int(view["skate_counts"].get("today") or 0)
    tomorrow_n = int(view["skate_counts"].get("tomorrow") or 0)
    weekend_n = int(view["skate_counts"].get("weekend") or 0)
    if today_n:
        word = plural_ru(today_n, "сеанс", "сеанса", "сеансов")
        line = f"Сегодня ещё {today_n} {word}"
        return line + (f", завтра — {tomorrow_n}" if tomorrow_n else "")
    if tomorrow_n:
        word = plural_ru(tomorrow_n, "сеанс", "сеанса", "сеансов")
        return f"Сегодня сеансов больше нет, завтра — {tomorrow_n} {word}"
    if weekend_n:
        word = plural_ru(weekend_n, "сеанс", "сеанса", "сеансов")
        return f"В выходные — {weekend_n} {word}"
    return ""


def city_hub_topic_line(view: Mapping[str, Any]) -> str:
    """Подстрока героя: тема страницы и настоящие числа (TASK-420, вариант B).

    «Массовое катание в Минске: сегодня 21 сеанс, от 7 BYN». Окно — первое из «сегодня / завтра /
    в выходные», где есть сеансы; цена — минимальная в том же окне. Нет склонения города, окна с сеансами
    или хаб открыт в окне — прежняя строка. Короткая: на телефоне одна–две строки, герой почти не растёт.
    """
    where = city_locative(str(view["city"]["name"]))
    key = next((k for k in _WINDOW_KEYS if int(view["skate_counts"].get(k) or 0)), None)
    if not where or key is None or view.get("when_explicit"):
        return _b_counts_line(view)
    n = int(view["skate_counts"][key])
    nb = "\u00a0"
    lead = {"today": "сегодня", "tomorrow": "завтра", "weekend": "в выходные"}[key]
    text_ = f"Массовое катание в {where}: {lead} {n}{nb}{plural_ru(n, 'сеанс', 'сеанса', 'сеансов')}"
    price = (view.get("skate_window_prices") or {}).get(key)
    if isinstance(price, Mapping) and price.get("lo"):
        currency = str(price.get("cur") or "BYN")
        lo, hi = int(price["lo"]), int(price["hi"] or price["lo"])
        shown = format_price_minor(lo, currency).replace(" ", nb)
        text_ += f", от {shown}" if hi > lo else f", {shown}"
    return text_


def _b_bar(view: Mapping[str, Any]) -> str:
    from src.application.style_b import brand_link, city_pill

    return brand_link() + city_pill("/#cities", format_public_name(str(view["city"]["name"])))


def _b_rinks(view: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [p for p in view.get("places") or [] if _is_rink(str(p.get("venue_type") or "ice"))]


def _b_upcoming(view: Mapping[str, Any]) -> str:
    from src.application.style_b import section, tile_html

    upcoming = list(view.get("upcoming") or [])
    slug = str(view["slug"])
    when = view.get("when")
    if not upcoming:
        if not when or not int(view["skate_counts"].get("all") or 0):
            return ""
        # Окно пустое, а сеансы в городе есть: не прячем блок молча — ведём в полный список.
        phrase = _when_phrase(when) or ""
        body = f'<p class="b-text">{_esc(phrase[:1].upper() + phrase[1:])} сеансов нет.</p>'
        if is_hub_day_key(when):
            # TASK-337: день остаётся выбранным, а рядом — ближайший день недели, где сеансы есть.
            chosen = date.fromisoformat(str(when))
            nearest = next(
                (d for d in sorted(view.get("day_counts") or {}) if d > chosen and view["day_counts"][d] > 0), None
            )
            if nearest is not None:
                from src.application.empty_state_telemetry import (
                    FALLBACK_SAME_RINK_DAY,
                    GOAL_ES_FALLBACK_CLICK,
                    SURFACE_CITY,
                    track_attrs,
                )

                key = parse_hub_window(nearest.isoformat(), view["now"]) or nearest.isoformat()
                day_href = _list_href(slug, w=key)
                day_track = track_attrs(
                    GOAL_ES_FALLBACK_CLICK,
                    fallback=FALLBACK_SAME_RINK_DAY,
                    target=day_href,
                    surface=SURFACE_CITY,
                    pos=1,
                )
                body += (
                    f'<p class="b-text">Ближайший день с сеансами: '
                    f'<a href="{_esc(day_href)}" {day_track}>{_esc(_day_label(nearest))}</a>, '
                    f'{view["day_counts"][nearest]}\u00a0{plural_ru(view["day_counts"][nearest], "сеанс", "сеанса", "сеансов")}.</p>'
                )
        more = f'<a class="b-more" href="{_esc(_list_href(slug, t="ice"))}">Все сеансы</a>'
        return section(_b_upcoming_title(when), body, aside_html=more, nosnippet=True)
    city_name = str(view["city"]["name"])
    today_n = int(view["skate_counts"].get("today") or 0)
    if when:
        # Список подборки знает окна, но не дни: для дня «Все» ведёт в общий список льда.
        all_href = _list_href(slug, t="ice", w=None if is_hub_day_key(when) else when)
    else:
        all_href = _list_href(slug, t="ice", w="today") if today_n else _list_href(slug, t="ice")
    by_slug = {str(p.get("slug") or ""): p for p in view.get("places") or []}
    tiles: list[str] = []
    seen_slugs: set[str] = set()
    from src.application.catalog_list_share import catalog_invite_link, invite_label_for_slot
    from src.shared.public_view_transitions import place_vt_name

    for card in upcoming:
        hhmm, day = _session_when(card, today=view["today"])
        arena_slug = str(card.get("arena_slug") or "").strip()
        href = place_path(city_name=city_name, slug=arena_slug) if arena_slug else "#"
        session_id = card.get("session_id")
        if session_id:
            href += f"?s={int(session_id)}"
        place = by_slug.get(arena_slug) or {}
        name = format_public_name(str(card.get("arena_name") or ""))
        badge = hhmm if day == "сегодня" else f"{day} {hhmm}"
        pv = place.get("photo_variants")
        vt_name = ""
        if arena_slug and arena_slug not in seen_slugs:
            seen_slugs.add(arena_slug)
            vt_name = place_vt_name(arena_slug)
        more_n = int(card.get("more_sessions") or 0)
        tile = tile_html(
            href=href,
            name=name,
            line=_tile_price_line(view, card, place) or day,
            more_line=f"ещё {more_n} {plural_ru(more_n, 'сеанс', 'сеанса', 'сеансов')}" if more_n > 0 else "",
            photo_url=place.get("photo_url"),
            photo_alt=name,
            toned=bool(place.get("display_tone")),
            badge=badge,
            badge_kind="time",
            photo_variants=pv if isinstance(pv, Mapping) else None,
            vt_name=vt_name,
        )
        arena_ref = place.get("id")
        if arena_ref is not None and session_id and href and href != "#":
            local_date = card.get("local_date")
            if hasattr(local_date, "year"):
                label = invite_label_for_slot(
                    {"local_date": local_date, "starts_at_local": card.get("starts_at_local")},
                    today=view["today"],
                )
            else:
                label = hhmm
            invite = catalog_invite_link(
                arena_ref=int(arena_ref),
                session_id=int(session_id),
                invite_label=label,
                place_name=name,
                fallback_href=href,
                css_class="b-tile__invite",
            )
            tile = f'<div class="b-tile-wrap">{invite}{tile}</div>'
        tiles.append(tile)
    more_label = ("Весь день" if when == "today" else "Все") if when else ("Весь день" if today_n else "Все")
    more = f'<a class="b-more" href="{_esc(all_href)}">{_esc(more_label)}</a>'
    return section(
        _b_upcoming_title(when),
        f'<div class="b-scroll">{"".join(tiles)}</div>',
        aside_html=more,
        klass="b-sec--flush",
    )


def _b_upcoming_title(when: str | None) -> str:
    """«Лёд в выходные», если хаб открыт в окне; без окна — «Ближайший лёд»."""
    phrase = _when_phrase(when)
    return f"Лёд {phrase}" if phrase else t("hub.nearest_ice")


def _b_route_row(*, href: str, icon: str, title: str, line: str, quick: str = "") -> str:
    """Строка «Что нужно». Ссылка — на всю строку; окна времени — отдельные ссылки поверх неё."""
    from src.application.catalog_icons import icon_svg

    line_html = f'<span class="b-row__line">{line}</span>' if line else ""
    return (
        f'<div class="b-row" data-route="{_esc(title)}"><span class="b-row__icon">{icon_svg(icon)}</span>'
        f'<span class="b-row__body"><a class="b-row__title b-row__link" href="{_esc(href)}">{_esc(title)}</a>'
        f"{line_html}{quick}</span>"
        f'{icon_svg("chevron", extra_class="b-row__go")}</div>'
    )


def _b_quick(slug: str, counts: Mapping[str, int], *, all_count: int, hot: str | None, **base: str) -> str:
    """Окна «Сегодня · Завтра · В выходные · Все» со счётчиками. Ноль — не ссылка: «Завтра —»."""
    labels = {"today": t("when.today"), "tomorrow": t("when.tomorrow"), "weekend": t("when.weekend")}
    parts: list[str] = []
    for key in _WINDOW_KEYS:
        n = int(counts.get(key) or 0)
        if n <= 0:
            parts.append(f"<span>{_esc(labels[key])} <small>—</small></span>")
            continue
        cls = ' class="hot"' if key == hot else ""
        parts.append(f'<a{cls} href="{_esc(_list_href(slug, w=key, **base))}">{_esc(labels[key])} <small>{n}</small></a>')
    if all_count > 0:
        parts.append(f'<a href="{_esc(_list_href(slug, **base))}">Все <small>{all_count}</small></a>')
    return f'<span class="b-quick">{"".join(parts)}</span>'


def _b_open_line(
    places: list[Mapping[str, Any]], open_places: list[Mapping[str, Any]], *, one: str = "открыто"
) -> str:
    """«3 открыты сейчас»; ``one`` — род единственного числа: место открыто, магазин открыт."""
    k = len(open_places)
    if not k:
        return ""
    word = plural_ru(k, one, "открыты", "открыты")
    return f"{k} {word} сейчас"


def _b_hockey_trainers_bit(view: Mapping[str, Any]) -> list[str]:
    """«2 тренера» в строке «С клюшкой»: сколько тренеров во вкладке «С клюшкой» каталога."""
    n = int(view.get("learn_hockey") or 0)
    return [_n_trainers(n)] if n else []


def _b_routes(view: Mapping[str, Any]) -> str:
    from src.application.style_b import section

    slug = str(view["slug"])
    rows: list[str] = []
    rinks = int(view.get("rink_count") or 0)
    if rinks:
        counts = view["skate_counts"]
        all_n = int(counts.get("all") or 0)
        line = f"{rinks}\u00a0{plural_ru(rinks, 'каток', 'катка', 'катков')}"
        quick = ""
        if all_n:
            quick = _b_quick(slug, counts, all_count=all_n, hot=view.get("hot_skate"), t="ice")
        else:
            line += " · " + t("hub.no_skate_times")
        rows.append(_b_route_row(href=_list_href(slug, t="ice"), icon="skate", title=t("route.skate"), line=_esc(line), quick=quick))
    ohm = view["ohm_counts"]
    centers = int(view.get("center_count") or 0)
    if int(ohm.get("all") or 0):
        n = int(view.get("ohm_arena_count") or 0)
        bits = [f"ОХМ на {n} {plural_ru(n, 'катке', 'катках', 'катках')}"]
        nxt = view.get("next_ohm")
        if isinstance(nxt, Mapping):
            hhmm, day = _session_when(nxt, today=view["today"])
            bits.append(f"ближайший в {hhmm}" if day == "сегодня" else f"ближайший {day} в {hhmm}")
        bits += _b_hockey_trainers_bit(view)
        quick = _b_quick(slug, ohm, all_count=int(ohm.get("all") or 0), hot=view.get("hot_ohm"), kind="ohm")
        rows.append(
            _b_route_row(
                href=_list_href(slug, kind="ohm"), icon="stick", title=t("chip.hockey"), line=_esc(" · ".join(bits)), quick=quick
            )
        )
    elif centers:
        line = " · ".join([f"{centers} {plural_ru(centers, 'центр', 'центра', 'центров')} по записи", *_b_hockey_trainers_bit(view)])
        rows.append(_b_route_row(href=_list_href(slug, kind="ohm", seg="centers"), icon="stick", title=t("chip.hockey"), line=_esc(line)))
    feed = view.get("matches")
    if feed:
        from src.application.site_matches_page import list_href as matches_href, route_row_line

        rows.append(
            _b_route_row(
                href=matches_href(str(view["city"]["name"])),
                icon="ticket",
                title=t("route.matches"),
                line=_esc(route_row_line(feed)),
            )
        )
    if slug == "minsk":
        from src.application import hockey_event
        from src.application.site_matches import DINAMO_HOME_PATH, scope_of

        if scope_of().dinamo:
            rows.append(_b_route_row(
                href=DINAMO_HOME_PATH, icon="ticket", title="Домашние матчи «Динамо-Минск»", line="КХЛ · Минск-Арена",
            ))
    service_n = int(view.get("service_count") or 0)
    if service_n:
        service_places = [p for p in view.get("places") or [] if p.get("in_sharpening")]
        bits = [f"{service_n} {plural_ru(service_n, 'место', 'места', 'мест')}"]
        open_line = _b_open_line(service_places, list(view.get("service_open") or []))
        if open_line:
            bits.append(open_line)
        rows.append(_b_route_row(href=_list_href(slug, svc="service"), icon="sharpen", title=t("route.service"), line=_esc(" · ".join(bits))))
    shop_n = int(view.get("shop_count") or 0)
    if shop_n:
        shops = [p for p in view.get("places") or [] if p.get("venue_type") == VENUE_TYPE_SHOP]
        bits = [f"{shop_n}\u00a0{plural_ru(shop_n, 'магазин', 'магазина', 'магазинов')}"]
        open_line = _b_open_line(shops, list(view.get("shops_open") or []), one="открыт")
        if open_line:
            bits.append(open_line)
        rows.append(_b_route_row(href=_list_href(slug, t="shop"), icon="shop", title=t("route.shops"), line=_esc(" · ".join(bits))))
    learn = view.get("learn")
    if learn is not None:
        bits = [_n_trainers(learn.count)]
        if learn.price:
            bits.append(f"от {_money(*learn.price)}")
        rows.append(_b_route_row(href=learn.href, icon="person", title=LEARN_TITLE, line=_esc(" · ".join(bits))))
    winter = view.get("winter")
    if winter:
        from src.application.winter_page import winter_city_path

        total, flooded = int(winter["total"]), int(winter["flooded"])
        line = f"{total}\u00a0{plural_ru(total, 'точка', 'точки', 'точек')} · " + (
            f"залиты {flooded}" if flooded else "ждём заливку"
        )
        rows.append(
            _b_route_row(href=winter_city_path(str(view["city"]["name"])), icon="rink", title="Зимой", line=_esc(line))
        )
    if not rows:
        return ""
    return section(t("hub.what"), f'<div class="b-list">{"".join(rows)}</div>', sec_id="city-sections")


def _b_kk_banner() -> str:
    """Баннер игры «КТО КОГО» после разделов города: ведёт на лендинг /kk (вместо строки в списке разделов)."""
    from src.application.kk_site_banner import kk_banner_section

    return kk_banner_section("sitehub")


def _b_trainers(view: Mapping[str, Any]) -> str:
    """Вход «Тренируете в …?» (TASK-350) — остаётся и в городе без тренеров. Список тренеров заменён
    единым блоком «Учиться с тренером» (TASK-354)."""
    return f'<section class="b-sec">{_b_city_coach_entry(str(view["city"].get("name") or ""))}</section>'


def _b_city_coach_entry(city_name: str) -> str:
    """«Тренируете в Минске?» — вход для тренера рядом с тренерами города, как на странице катка (TASK-350)."""
    loc = city_locative(city_name) if city_name else None
    title = f"Тренируете в {loc}?" if loc else t("coach.entry_first_title")
    return (
        '<a class="b-coach tg-out" href="/trainers?utm_source=glide&amp;utm_medium=city_hub">'
        '<span class="b-coach__ic" aria-hidden="true">+</span>'
        f'<span class="b-coach__t"><b>{_esc(title)}</b><span>{_esc(t("coach.city_sub"))}</span></span>'
        f'<span class="b-coach__go">{_esc(t("coach.entry_go"))}&nbsp;›</span></a>'
    )


def _b_minsk_rink_list(view: Mapping[str, Any], rinks: list[Mapping[str, Any]]) -> str:
    from src.application.style_b import section

    upcoming = view.get("week_comparison") or {}
    places = sorted(
        (rink for rink in rinks if rink.get("slug")),
        key=lambda rink: (rink["id"] not in upcoming, format_public_name(rink["name"]).casefold()),
    )
    if not places:
        return ""
    rows = []
    for rink in places:
        address = format_street_address(rink["address"])
        amenities = rink["amenities"]
        details = [address] if address else []
        if amenities.get("skate_rental") is True:
            details.append("Прокат коньков")
        card = upcoming.get(rink["id"])
        if _is_hockey_center(rink):
            details.append("Массового катания нет")
        elif not card:
            details.append("На ближайшие 7 дней сеансы не опубликованы")
        line = _esc(" · ".join(details))
        if card:
            clock, day = _session_when(card, today=view["today"])
            # TASK-435 AC-7: цены за неделю диапазоном («11–12 BYN»), а не цена ближайшего сеанса.
            week = (view.get("arena_prices") or {}).get(rink["id"])
            ranges = arena_price_ranges(week)
            currency = str((week or {}).get("currency_code") or card["currency_code"] or "BYN")
            prices = [("взрослый", "adult"), ("детский", "child"), ("взрослый с прокатом", "with_rental")]
            price_line = " · ".join(
                f"{label} {money_range(ranges[key], currency)}" for label, key in prices if ranges.get(key)
            )
            session_line = _esc(f"Ближайший сеанс: {day} в {clock}")
            line = "<br>".join(part for part in (line, session_line, _esc(price_line)) if part)
        rows.append(
            _b_route_row(
                href=place_path(city_name=str(view["city"]["name"]), slug=rink["slug"]),
                icon="skate",
                title=format_public_name(rink["name"]),
                line=line,
            )
        )
    return section("Катки на ближайшие 7 дней", f'<div class="b-list">{"".join(rows)}</div>', sec_id="rinks")


def _b_price_cell(key: str, label: str, ranges: Mapping[str, list[int]], currency: str) -> str:
    """Клетка цены: «8,50–9<span> BYN</span>». Нет цены — пустая клетка, без «—» и «0»."""
    body = money_range_body(ranges.get(key) or [])
    if not body:
        return f'<td data-k="{_esc(label)}"></td>'
    return (
        f'<td data-k="{_esc(label)}">{_esc(body)}'
        f'<span class="b-cost__u"> {_esc(currency_label_ru(currency))}</span></td>'
    )


def _b_price_table(view: Mapping[str, Any]) -> str:
    """TASK-435: «Цены на массовое катание» (#ceny) — арена · взрослый · детский · прокат за неделю."""
    table = view.get("price_table")
    if not isinstance(table, Mapping) or not table.get("rows"):
        return ""
    city_name = str(view["city"]["name"])
    cols = (
        ("adult", t("hub.prices_col_adult")),
        ("child", t("hub.prices_col_child")),
        ("rental", t("hub.prices_col_rental")),
    )
    head = f'<th scope="col">{_esc(t("hub.prices_col_rink"))}</th>' + "".join(
        f'<th scope="col">{_esc(label)}</th>' for _, label in cols
    )
    body = []
    for row in table["rows"]:
        href = place_path(city_name=city_name, slug=str(row["slug"]))
        cells = "".join(_b_price_cell(key, label, row["ranges"], str(row["currency_code"])) for key, label in cols)
        body.append(
            f'<tr><th scope="row"><a class="b-cost__name" href="{_esc(href)}">{_esc(row["name"])}</a></th>{cells}</tr>'
        )
    proof = (
        '<div class="b-proof" data-nosnippet>'
        '<svg class="b-proof__ic" viewBox="0 0 24 24" aria-hidden="true" focusable="false">'
        f'<path d="M20 6 9 17l-5-5"/></svg><span>{_esc(t("hub.prices_checked", day=table["checked"]))}</span></div>'
    )
    return (
        '<section class="b-sec" id="ceny" aria-labelledby="ceny-t"><div class="b-sec__head">'
        f'<h2 class="b-h2" id="ceny-t">{_esc(t("hub.prices_title"))}</h2></div>{proof}'
        f'<div class="b-cost"><table class="b-cost__t"><thead><tr>{head}</tr></thead>'
        f'<tbody>{"".join(body)}</tbody></table></div></section>'
    )


def _b_all_places(view: Mapping[str, Any]) -> str:
    from src.application.catalog_icons import icon_svg

    places = list(view.get("places") or [])
    if len(places) < 2:
        return ""
    city_name = str(view["city"]["name"])
    groups: list[str] = []
    for title, group in city_hub_place_groups(places):
        links = []
        for p in group:
            label = _esc(format_public_name(p["name"]))
            if p.get("slug"):
                links.append(f'<a href="{_esc(place_path(city_name=city_name, slug=p["slug"]))}">{label}</a>')
            else:
                links.append(label)
        groups.append(f"<p><b>{title}:</b> {', '.join(links)}</p>")
    city_id = view["city"].get("id")
    if city_id:
        groups.append(
            f'<p class="b-details__more"><a href="/suggest?city={int(city_id)}">'
            "Знаете место, которого здесь нет? →</a></p>"
        )
    return (
        '<section class="b-sec"><details class="b-details">'
        f'<summary>Все места города · {len(places)}{icon_svg("down")}</summary>'
        f'<div class="b-details__body">{"".join(groups)}</div></details></section>'
    )


def _b_city_suggest(view: Mapping[str, Any]) -> str:
    # Заметный вход в заявку под «Все места города» — не только катки (PDEC-028).
    city = dict(view.get("city") or {})
    city_id = city.get("id")
    if not city_id:
        return ""
    name = _esc(city_locative(str(city.get("name") or "")))
    return (
        '<section class="b-sec b-city-suggest">'
        f'<h2 class="b-city-suggest__title">Нет нужного места в {name}?</h2>'
        '<p class="b-city-suggest__lead">Каток, магазин, мастерская или двор, где залили лёд, — '
        'расскажите, мы проверим и добавим.</p>'
        f'<a class="b-city-suggest__link" href="/suggest?city={int(city_id)}">Предложить место</a>'
        '</section>'
    )


def _b_for_you(view: Mapping[str, Any]) -> str:
    """TASK-291: «Для вас» — до трёх мест под «Что нужно», те же плитки, что «Рядом».

    Места остаются в своих разделах: ряд — указатель, не новый каталог. Пусто — ряда нет.
    """
    from src.application.style_b import section, tile_html

    items = list(view.get("for_you") or [])[:3]
    if not items:
        return ""
    tiles = []
    for item in items:
        name = format_public_name(str(item.get("name") or ""))
        tiles.append(
            tile_html(
                href=str(item.get("path") or ""),
                name=name,
                line=str(item.get("kind_label") or ""),
                photo_url=item.get("photo_url"),
                photo_alt=name,
            )
        )
    return section("Для вас", f'<div class="b-scroll">{"".join(tiles)}</div>', klass="b-sec--flush")


def _b_nearby(view: Mapping[str, Any], *, title: str) -> str:
    from src.application.empty_state_telemetry import (
        FALLBACK_NEARBY_CITY,
        GOAL_ES_FALLBACK_CLICK,
        SURFACE_CITY,
        track_attrs,
    )

    return nearby_section_html(
        view.get("nearby"),
        title=title,
        track_attrs_for=lambda item, pos, href: track_attrs(
            GOAL_ES_FALLBACK_CLICK,
            fallback=FALLBACK_NEARBY_CITY,
            target=href,
            pos=pos,
            surface=SURFACE_CITY,
        ),
    )


def _b_minutes_until(hhmm: str, now_local: datetime) -> int | None:
    try:
        h, m = (int(x) for x in hhmm.split(":")[:2])
    except ValueError:
        return None
    return h * 60 + m - (now_local.hour * 60 + now_local.minute)


def _b_soon(minutes: int) -> str:
    if minutes < 60:
        return f"через {minutes} мин"
    h, m = divmod(minutes, 60)
    return f"через {h} ч {m} мин" if m else f"через {h} ч"


def _b_place_session_href(view: Mapping[str, Any], rink: Mapping[str, Any], session_id: int) -> str | None:
    slug = str(rink.get("slug") or "").strip()
    if not slug or session_id <= 0:
        return None
    base = place_path(city_name=str(view["city"]["name"]), slug=slug)
    return base + place_query(session_id=session_id)


def _b_one_today(view: Mapping[str, Any], rink: Mapping[str, Any]) -> str:
    from src.application.session_load import live_seats_html
    from src.application.style_b import section

    today = view["today"]
    rows = [r for r in view.get("week_rows") or [] if r.get("local_date") == today]
    local_now = view["local_now"]
    tickets: list[str] = []
    marked = False
    fallback_href = (
        place_path(city_name=str(view["city"]["name"]), slug=str(rink.get("slug") or "")) if rink.get("slug") else "#"
    )
    for row in rows:
        start = format_clock(str(row.get("starts_at_local") or ""))
        end = format_clock(str(row.get("ends_at_local") or ""))
        minutes = _b_minutes_until(start, local_now)
        if minutes is not None and minutes < 0:
            continue
        sid = row.get("id")
        href = _b_place_session_href(view, rink, int(sid)) if sid is not None else fallback_href
        sub = [f"до {end}"] if end else []
        klass = "b-ticket"
        if not marked and minutes is not None:
            marked = True
            klass += " b-ticket--dark"
            sub.append(_b_soon(minutes))
        sub_html = f'<span class="b-ticket__sub">{_esc(" · ".join(sub))}</span>' if sub else ""
        sid_attr = f' data-session-id="{int(sid)}"' if sid is not None else ""
        seats = live_seats_html(row.get("capacity_note"))
        tickets.append(
            f'<a class="{klass}" href="{_esc(href or "#")}"{sid_attr}>'
            f'<span class="b-ticket__time">{_esc(start)}</span>{seats}{sub_html}</a>'
        )
    amenities = rink.get("amenities") if isinstance(rink.get("amenities"), Mapping) else {}
    price = price_sentence(
        list(view.get("week_rows") or []),
        has_rental=bool(amenities.get("skate_rental")),
        has_sharpening=bool(amenities.get("skate_sharpening")),
    )
    price_html = f'<p class="b-text">{_esc(price)}.</p>' if price else ""
    if not tickets:
        if not price_html:
            return ""
        body = f'<p class="b-text">Сегодня сеансов больше нет.</p>{price_html}'
    else:
        body = f'<div class="b-tickets">{"".join(tickets)}</div>{price_html}'
    aside = f'<span class="b-aside">{_esc(_b_today_kicker(view))}</span>'
    return section(t("hub.today"), body, aside_html=aside, nosnippet=True)


def _b_one_week(view: Mapping[str, Any], rink: Mapping[str, Any]) -> str:
    from src.application.session_load import live_seats_html
    from src.application.style_b import section

    days = [d for d in week_days(list(view.get("week_rows") or []), today=view["today"]) if d["date"] != view["today"]]
    if not days:
        return ""
    rows = []
    for d in days:
        klass = "b-table__row b-table__row--end" if d["weekend"] else "b-table__row"
        label = d["label"]
        if label not in ("сегодня", "завтра"):
            label = f"{label}, {d['date'].day}"
        label = label[:1].upper() + label[1:]
        sessions = [s for s in d.get("sessions") or [] if s.get("id") is not None]
        if sessions:
            ticket_bits: list[str] = []
            for slot in sessions:
                href = _b_place_session_href(view, rink, int(slot["id"]))
                if not href:
                    continue
                seats = live_seats_html(slot.get("capacity_note"))
                ticket_bits.append(
                    f'<a class="b-ticket b-ticket--week" href="{_esc(href)}" data-session-id="{int(slot["id"])}">'
                    f'<span class="b-ticket__time">{_esc(slot["time"])}</span>{seats}</a>'
                )
            times_html = f'<div class="b-tickets b-tickets--week">{"".join(ticket_bits)}</div>'
        else:
            times = d["collapsed"] or " · ".join(d["times"])
            times_html = f'<span class="b-table__times">{_esc(times)}</span>'
        rows.append(
            f'<div class="{klass}"><span class="b-table__day">{_esc(label)}</span>'
            f'<div class="b-table__times">{times_html}</div>'
            f'<span class="b-table__count">{len(d["times"])}</span></div>'
        )
    return section(t("hub.week"), f'<div class="b-table">{"".join(rows)}</div>', nosnippet=True)


def _b_rink_arrive(rink: Mapping[str, Any], *, base_url: str, city_id: int, show_phone_buttons: bool = True) -> str:
    from src.application.catalog_icons import icon_svg
    from src.application.public_web_cta import place_action_links
    from src.application.style_b import section

    links = place_action_links(rink, base_url=base_url, surface="selection_page", city_id=city_id)
    street = format_street_address(str(rink.get("address") or ""))
    head = ""
    if street:
        head = f'<div><b class="b-text" style="display:block;font-weight:600">{_esc(street)}</b>'
        head += f'<span class="b-note">{_esc(format_public_name(str(rink.get("name") or "")))}</span></div>'
    buttons = []
    if show_phone_buttons and links.get("tel"):
        buttons.append(
            f'<a class="b-btn" href="{_esc(links["tel"])}" data-catalog-phone-beacon="{_esc(links.get("tel_beacon"))}">'
            f'{icon_svg("phone")}{_esc(t("cta.call"))}</a>'
        )
    if links.get("route"):
        href, blank = links["route"]
        attrs = ' rel="noopener nofollow" target="_blank"' if blank else ' rel="nofollow"'
        buttons.append(f'<a class="b-btn" href="{_esc(href)}"{attrs}>{icon_svg("route")}{_esc(t("cta.route"))}</a>')
    if len(buttons) == 1:
        btn_html = buttons[0]
    else:
        btn_html = f'<div class="b-btns">{"".join(buttons)}</div>' if buttons else ""
    return section(t("hub.directions"), head + btn_html)


def _b_phone_block(view: Mapping[str, Any], rink: Mapping[str, Any], *, base_url: str) -> str:
    from src.application.catalog_icons import icon_svg
    from src.application.public_web_cta import place_action_links
    from src.application.style_b import section

    city_id = int(view["city"]["id"])
    links = place_action_links(rink, base_url=base_url, surface="selection_page", city_id=city_id)
    name = format_public_name(str(rink.get("name") or ""))
    calls: list[str] = []
    numbers = [n.strip() for n in str(rink.get("phone") or "").split(";") if n.strip()]
    for i, number in enumerate(numbers[:2]):
        if not is_valid_public_phone(number):
            continue
        klass = "b-call b-call--dark" if i == 0 else "b-call"
        calls.append(
            f'<a class="{klass}" href="tel:{_esc(tel_href(number))}" data-catalog-phone-beacon="{_esc(links.get("tel_beacon"))}">'
            f'{icon_svg("phone")}<span class="b-call__num">{_esc(format_phone_display(number))}</span></a>'
        )
    if not calls:
        return ""
    follow = ""
    if rink.get("id") is not None:
        href = public_telegram_cta_url(
            base_url,
            start_param=follow_start_param(int(rink["id"])),
            surface="selection_page",
            city_id=city_id,
            arena_id=int(rink["id"]),
        )
        if href:
            follow = (
                f'<a class="b-follow" href="{_esc(href)}">{icon_svg("bell")}<span>'
                f'<b>{_esc(t("cta.follow_rink"))}</b><span>Напишем в Telegram, когда появится расписание</span></span></a>'
            )
    body = f'<p class="b-text">{_esc(t("hub.phone_when", name=name))}</p>' + "".join(calls) + follow
    return section(t("hub.when_title"), body, nosnippet=True)


def _b_body(
    view: Mapping[str, Any],
    *,
    base_url: str,
    cta_url: str | None,
    share: Mapping[str, str],
    story_image_url: str | None,
    coach_href: str,
) -> str:
    from src.application.style_b import hero_html, share_html

    city_name = format_public_name(str(view["city"]["name"]))
    city_id = int(view["city"]["id"])
    variant = str(view.get("variant") or "many")
    rinks = _b_rinks(view)
    with_photo = [p for p in rinks if p.get("photo_hero")]
    # Герой — самое крупное фото крытого катка: уличный каток и маленький кадр — запасные.
    with_photo.sort(key=lambda p: (str(p.get("venue_type")) != "ice", -int(p.get("photo_width") or 0)))
    hero_place = with_photo[0] if with_photo else None
    photo = hero_place.get("photo_hero") if hero_place else None
    hero_variants = hero_place.get("photo_variants") if hero_place else None
    if not isinstance(hero_variants, Mapping):
        hero_variants = None
    toned = bool(hero_place.get("display_tone")) if hero_place else False
    alt = format_public_name(str(hero_place.get("name") or "")) if hero_place else ""
    from src.application.catalog_list_share import catalog_selection_share_button, city_hub_share_endpoint

    share_pick = ""
    if int(view.get("rink_count") or 0) > 0:
        share_pick = catalog_selection_share_button(endpoint=city_hub_share_endpoint(view))
    share_block = share_pick + share_html(
        share, telegram_url=None, story_image_url=story_image_url, telegram_link_only=True
    )
    from src.application.site_matches_page import feed_section

    from src.application.kk_site_banner import kk_banner_html

    # Баннер игры — карточкой в ленте «Хоккей в <городе>», рядом с матчами; ленты нет — своя секция.
    kk_card = kk_banner_html("sitehub", card=True)
    matches_block = feed_section(
        view.get("matches"), city_name=str(view["city"]["name"]), base_url=base_url, city_id=city_id,
        extra_card=kk_card,
    )
    kk_banner = "" if (kk_card and kk_card[:40] in matches_block) else _b_kk_banner()
    if variant == VARIANT_ONE and rinks:
        rink = rinks[0]
        rink_name = format_public_name(str(rink.get("name") or ""))
        place_view = view.get("one_rink_place_view")
        if isinstance(place_view, Mapping):
            week_n = int(place_view.get("session_count") or 0)
        else:
            week_n = len(view.get("week_rows") or [])
        sub = rink_name
        if rink.get("slug"):
            href = place_path(city_name=str(view["city"]["name"]), slug=str(rink["slug"]))
            sub = f'<a href="{_esc(href)}">{_esc(rink_name)}</a>'
        else:
            sub = _esc(rink_name)
        if week_n:
            sub += f" · {week_n} {plural_ru(week_n, 'сеанс', 'сеанса', 'сеансов')} на этой неделе"
        rv = rink.get("photo_variants")
        hero = hero_html(
            title=t("hub.on_ice", city=city_name),
            title_break="на льду",
            sub_html=f"<span data-nosnippet>{sub}</span>",
            photo_url=rink.get("photo_hero"),
            photo_alt=rink_name,
            toned=bool(rink.get("display_tone")),
            bar_html=_b_bar(view),
            photo_variants=rv if isinstance(rv, Mapping) else None,
        )
        schedule_block = ""
        if isinstance(place_view, Mapping) and rink.get("slug"):
            from src.application.place_page import _b_schedule
            from src.application.public_web_cta import place_action_links

            place_base = place_path(city_name=str(view["city"]["name"]), slug=str(rink["slug"]))
            card = place_view.get("card") if isinstance(place_view.get("card"), Mapping) else rink
            links = place_action_links(
                card,
                base_url=base_url,
                surface="selection_page",
                city_id=city_id,
            )
            schedule_block = _b_schedule(place_view, base_path=place_base, invite=False, links=links)
        else:
            schedule_block = _b_one_today(view, rink) + _b_one_week(view, rink)
        return "".join(
            [
                hero,
                schedule_block,
                render_learn_block(view.get("learn")),
                matches_block,
                _b_rink_arrive(rink, base_url=base_url, city_id=city_id),
                _b_nearby(view, title=t("hub.nearby")),
                _b_trainers(view),
                share_block,
            ]
        )
    if variant == VARIANT_PHONE and rinks:
        rink = rinks[0]
        rv = rink.get("photo_variants")
        hero = hero_html(
            title=t("hub.on_ice", city=city_name),
            title_break="на льду",
            sub_html=_esc(format_public_name(str(rink.get("name") or ""))) if len(rinks) == 1 else "",
            photo_url=rink.get("photo_hero"),
            photo_alt=format_public_name(str(rink.get("name") or "")),
            toned=bool(rink.get("display_tone")),
            bar_html=_b_bar(view),
            photo_variants=rv if isinstance(rv, Mapping) else None,
        )
        blocks = [hero, matches_block]
        for r in rinks:
            blocks.append(_b_phone_block(view, r, base_url=base_url))
            blocks.append(_b_rink_arrive(r, base_url=base_url, city_id=city_id, show_phone_buttons=False))
        blocks.append(render_learn_block(view.get("learn")))
        blocks.append(_b_nearby(view, title=t("hub.nearby_scheduled")))
        blocks.append(_b_trainers(view))
        blocks.append(share_block)
        return "".join(blocks)
    minsk = view["slug"] == "minsk" and bool(rinks)
    rink_list = _b_minsk_rink_list(view, rinks) if minsk else ""
    routes = _b_routes(view)
    sub_html = f"<span data-nosnippet>{_esc(city_hub_topic_line(view))}</span>"
    price_table = _b_price_table(view)
    if rink_list:
        sub_html += ' · <a href="#rinks">Список катков</a>'
    if price_table:
        sub_html += f' · <a href="#ceny">{_esc(t("hub.prices_link"))}</a>'
    if rink_list and routes:
        sub_html += ' · <a href="#city-sections">Все разделы</a>'
    hero = hero_html(
        title="Катки Минска" if minsk else t("hub.on_ice", city=city_name),
        title_break="" if minsk else "на льду",
        sub_html=sub_html,
        kicker=_b_today_kicker(view),
        photo_url=photo,
        photo_alt=alt,
        toned=toned,
        photo_variants=hero_variants,
        bar_html=_b_bar(view),
    )
    empty = ""
    if not view.get("places"):
        empty = '<section class="b-sec"><p class="b-text">В этом городе пока нет опубликованных мест.</p></section>'
    return "".join(
        [
            hero,
            _b_when_switch(view) if int(view["skate_counts"].get("all") or 0) else "",
            _b_upcoming(view),
            render_learn_block(view.get("learn")),
            matches_block,
            routes,
            kk_banner,
            rink_list,
            price_table,
            _b_for_you(view),
            empty,
            _b_all_places(view),
            _b_city_suggest(view),
            _b_trainers(view),
            share_block,
        ]
    )
