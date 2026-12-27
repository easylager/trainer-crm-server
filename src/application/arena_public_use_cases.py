"""
Read-only Ice Discovery public API (TASK-051).

Tier A/B/C is computed on read from future public_skate|open_ice sessions and
profile completeness. There is no stored data_tier column.
"""
from __future__ import annotations

import json
import math
from datetime import date, datetime, timedelta, timezone
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.arena_visit_info import visit_view
from src.application.arena_media import attach_arena_media_payloads
from src.application.catalog_shop_brands import attach_shop_brands, brands_for_shop
from src.application.catalog_search import query_wants_ohm, rank_cities, rank_people, rank_places
from src.application.arena_profile import (
    AMENITY_LABELS_RU,
    ARENA_PROFILE_STATUS_PUBLISHED,
    hours_for_weekday,
    format_intervals_ru,
    has_known_hours,
    hours_groups,
    intervals_for_weekday,
    normalize_hhmm,
    SHOP_DISCIPLINE_KEYS,
    SHOP_SERVICE_KEYS,
    is_in_season,
    public_http_url,
)
from src.application.ice_time_windows import TimeWindow, resolve_list_window, resolve_window
from src.application.place_links import place_path
from src.application.ice_session_use_cases import (
    CLIENT_ICE_SESSION_KINDS,
    DEFAULT_ARENA_TZ,
    STATUS_ACTIVE,
    serialize_ice_session,
)
from src.application.subscription_tier_use_cases import get_trainer_booking_availability
from src.application.training_group_use_cases import (
    TG_RECRUITING,
    batch_open_groups_count_for_trainers,
    list_open_training_groups_catalog,
)
from src.application.trainer_use_cases import list_active_trainers_for_client
from src.shared.public_display import format_clock, short_day_word
from src.shared.arena_schedule_mode import (
    PHONE_LINE,
    SCHEDULE_MODE_PHONE,
    SCHEDULE_MODE_SEASON_CLOSED,
    arena_schedule_mode_sql,
    normalize_schedule_mode,
    schedule_mode_public_fields,
    season_closed_user_line,
)
from src.shared.catalog_visibility import CATALOG_LISTED_SQL
from src.shared.currency import currency_for_country
from src.shared.catalog_sharpening import (
    SHARPENING_MONTH_PARAM,
    SHARPENING_SECTION_SQL,
    is_sharpening_section_keys,
    row_in_sharpening_section,
)
from src.shared.ice_discovery_scope import (
    PUBLIC_ARENA_VISIBLE_SQL,
    PUBLIC_CITY_SCOPE_SQL,
    ice_discovery_countries,
    public_city_scope_sql,
    public_scope_params,
)
from src.shared.notification_hours import NOTIFICATION_TZ, working_hours_between
from src.shared.phone_guard import sanitize_public_phone
from src.shared.venue_types import (
    DEFAULT_HIDDEN_VENUE_TYPES,
    has_public_skating,
    VENUE_TYPE_CHOREO,
    VENUE_TYPE_GYM,
    VENUE_TYPE_ICE,
    VENUE_TYPE_KEYS,
    VENUE_TYPE_OUTDOOR,
    VENUE_TYPE_POOL,
    VENUE_TYPE_SHOP,
    normalize_venue_type,
    venue_card_cta,
    venue_site_label,
    venue_type_chip,
    venue_type_icon,
    venue_type_noun,
)
from src.shared.dossier_public_text import (
    sanitize_opening_hours_for_public,
    sanitize_public_district,
    scrub_dossier_leaks_from_public_text,
)
from src.shared.public_trainer_payload import sanitize_trainer_for_public_catalog
from src.shared.currency import currency_label_ru

INTENT_SKATE = "skate"
INTENT_COACH = "coach"
INTENT_GROUP = "group"
INTENT_OHM = "ohm"
ICE_INTENTS = (INTENT_SKATE, INTENT_COACH, INTENT_GROUP, INTENT_OHM)

TIER_A = "A"
TIER_B = "B"
TIER_C = "C"

DEFAULT_LIST_LIMIT = 50
MAX_LIST_LIMIT = 100
SEARCH_LIMIT = 8

# PDEC-005: vitrine shows only slots that have not started. An in-progress
# session is past — live line / pin / hub card all show start time, so
# "12:45 сегодня" at 13:10 is a lie even if the ice is still open.
# Каток с закрытым сезоном (TASK-204) сеансов не показывает нигде: ни в ленте, ни в
# списках, ни в счётчиках. Подзапрос по s.arena_id — фрагмент не зависит от алиасов
# вызывающего запроса.
_NOT_SEASON_CLOSED_SQL = """NOT EXISTS (
        SELECT 1 FROM arena_profiles sc
        WHERE sc.arena_id = s.arena_id AND sc.schedule_mode = 'season_closed'
    )"""

_CURRENT_SESSION_SQL = f"""
    s.status = :st
    AND s.kind IN ('public_skate', 'open_ice')
    AND s.starts_at_utc > :now
    AND (s.valid_until IS NULL OR s.valid_until >= :now)
    AND {_NOT_SEASON_CLOSED_SQL}
"""

_OHM_SESSION_SQL = f"""
    s.status = :st
    AND s.kind = 'hockey_practice'
    AND s.starts_at_utc > :now
    AND (s.valid_until IS NULL OR s.valid_until >= :now)
    AND {_NOT_SEASON_CLOSED_SQL}
"""


def _arena_local_today_expr(tz_sql: str) -> str:
    """Календарный день :now в поясе арены. Пустой пояс — Europe/Minsk, как у сеансов."""
    tz = f"COALESCE(NULLIF(BTRIM({tz_sql}), ''), '{DEFAULT_ARENA_TZ}')"
    return f"(CAST(:now AS timestamptz) AT TIME ZONE {tz})::date"

# Хоккейный центр по записи — не сеанс ОХМ и не массовое катание.
_NOT_HOCKEY_CENTER_SQL = "COALESCE(p.amenities->>'hockey_center', '') <> 'true'"


def _today_minsk() -> date:
    """Calendar day for Ice copy and default feed window (UTC+3, no DST)."""
    return datetime.now(ZoneInfo(NOTIFICATION_TZ)).date()


class IcePublicQueryError(ValueError):
    """Invalid public Ice query (bbox, near, intent, missing geo)."""


def compute_data_tier(*, has_future_public_ice: bool, profile_complete: bool) -> str:
    """A = live public ice; B = contacts/photos/hours; C = address only."""
    if has_future_public_ice:
        return TIER_A
    if profile_complete:
        return TIER_B
    return TIER_C


def profile_is_complete(row: Mapping[str, Any]) -> bool:
    phone = sanitize_public_phone(row.get("phone"))
    website = str(row.get("website_url") or "").strip()
    hours = _as_mapping(row.get("opening_hours"))
    has_media = bool(row.get("has_media"))
    return bool(phone or website or hours or has_media)


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlmb = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2
    return round(2 * radius * math.asin(min(1.0, math.sqrt(a))), 2)


def parse_bbox(raw: str | None) -> tuple[float, float, float, float] | None:
    if not raw or not str(raw).strip():
        return None
    parts = [p.strip() for p in str(raw).split(",")]
    if len(parts) != 4:
        raise IcePublicQueryError("bbox must be min_lat,min_lon,max_lat,max_lon")
    try:
        min_lat, min_lon, max_lat, max_lon = (float(p) for p in parts)
    except ValueError as exc:
        raise IcePublicQueryError("bbox must be four numbers") from exc
    if min_lat > max_lat:
        min_lat, max_lat = max_lat, min_lat
    if min_lon > max_lon:
        min_lon, max_lon = max_lon, min_lon
    return min_lat, min_lon, max_lat, max_lon


def parse_near(raw: str | None) -> tuple[float, float] | None:
    if not raw or not str(raw).strip():
        return None
    parts = [p.strip() for p in str(raw).split(",")]
    if len(parts) != 2:
        raise IcePublicQueryError("near must be lat,lon")
    try:
        return float(parts[0]), float(parts[1])
    except ValueError as exc:
        raise IcePublicQueryError("near must be two numbers") from exc


def parse_intent(raw: str | None) -> str:
    value = (raw or INTENT_SKATE).strip().lower() or INTENT_SKATE
    if value not in ICE_INTENTS:
        raise IcePublicQueryError("intent must be skate, coach, group or ohm")
    return value


def parse_season_filter(raw: str | None) -> str | None:
    """``season=winter`` — только катки закрытого сезона; пусто — обычная лента."""
    value = (raw or "").strip().lower()
    if not value:
        return None
    if value != "winter":
        raise IcePublicQueryError("season must be winter")
    return "winter"


def _is_closed_season_row(row: Mapping[str, Any], *, month: int) -> bool:
    start = row.get("season_start_month")
    end = row.get("season_end_month")
    if start is None or end is None:
        return False
    return not is_in_season(start, end, month)


def parse_venue_type_filter(raw: str | None) -> set[str]:
    """``"gym"`` или ``"ice,gym"`` → множество ключей; пусто → без фильтра.

    В отличие от ``normalize_venue_type`` здесь неизвестный ключ — ошибка:
    это параметр запроса, и молча отдать «все площадки» вместо запрошенных
    значит показать клиенту каток там, где он просил зал.
    """
    value = (raw or "").strip().lower()
    if not value:
        return set()
    keys = {part.strip() for part in value.split(",") if part.strip()}
    unknown = keys - set(VENUE_TYPE_KEYS)
    if unknown:
        raise IcePublicQueryError(
            "venue_type must be one of: " + ", ".join(VENUE_TYPE_KEYS)
        )
    return keys


def _amenity_on(value: Any) -> bool:
    """JSONB true и строка ``true`` — одно и то же, как ``(amenities ->> k) = 'true'`` на сайте."""
    return value is True or (isinstance(value, str) and value.strip().lower() == "true")


def _row_has_any_amenity(row: Mapping[str, Any], keys: tuple[str, ...] | list[str]) -> bool:
    amenities = _as_mapping(row.get("amenities"))
    return any(_amenity_on(amenities.get(k)) for k in keys)


# ?svc=rental — отдельный фильтр, не раздел «Заточка».
# Прокат коньков только на льду: на лыжероллерной трассе тот же ключ — прокат роликов.
_ICE_RENTAL_VENUE_TYPES = frozenset({VENUE_TYPE_ICE, VENUE_TYPE_OUTDOOR})
SKATE_RENTAL_SQL = (
    "(p.amenities ->> 'skate_rental') = 'true'"
    " AND COALESCE(a.venue_type, 'ice') IN ('ice', 'outdoor')"
)


def is_skate_rental_keys(keys: tuple[str, ...] | list[str] | None) -> bool:
    return tuple(str(key) for key in (keys or ()) if key) == ("skate_rental",)


def row_in_skate_rental(row: Mapping[str, Any]) -> bool:
    """Прокат коньков: ``skate_rental`` только у ``ice`` и ``outdoor``."""
    venue = normalize_venue_type(row.get("venue_type"))
    if venue not in _ICE_RENTAL_VENUE_TYPES:
        return False
    return _amenity_on(_as_mapping(row.get("amenities")).get("skate_rental"))


def _venue_type_facets(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Сколько площадок каждого типа есть в этой выдаче — чипы без пустышек.

    Город, где одни катки, не должен показывать чип «Бассейн»: пустой фильтр
    читается как поломка, а не как «таких тут нет».
    """
    counts: dict[str, int] = {}
    for row in rows:
        key = normalize_venue_type(row.get("venue_type"))
        counts[key] = counts.get(key, 0) + 1
    return [
        {"key": key, "chip": venue_type_chip(key), "count": counts[key]}
        for key in VENUE_TYPE_KEYS
        if counts.get(key)
    ]


def _as_mapping(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return {}
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    if isinstance(value, Mapping):
        return dict(value)
    return {}


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iso(value: datetime | date | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        utc = _as_utc(value)
        return None if utc is None else utc.isoformat()
    return value.isoformat()


def _hhmm(value: Any) -> str | None:
    if value is None:
        return None
    if hasattr(value, "hour"):
        return f"{value.hour:02d}:{value.minute:02d}"
    raw = str(value)
    return raw[:5] if raw else None


def _plural_ru(n: int, one: str, few: str, many: str) -> str:
    n_abs = abs(int(n)) % 100
    if 11 <= n_abs <= 14:
        return many
    last = n_abs % 10
    if last == 1:
        return one
    if 2 <= last <= 4:
        return few
    return many


def _format_price_minor(minor: int | None, currency: str) -> str:
    if minor is None:
        return ""
    major = int(minor) / 100.0
    label = currency_label_ru(currency)
    if major == int(major):
        return f"{int(major)} {label}"
    return f"{major:.2f} {label}"


def _date_label(local_date: date, today: date) -> str:
    """Начало строки ленты: «Сегодня» / «Завтра» / «Пт». ISO-дату люди не видят (craft-guide)."""
    return short_day_word(local_date, today=today).capitalize()


def _completeness_score(row: Mapping[str, Any]) -> int:
    score = 0
    for key in ("phone", "website_url", "short_description", "district"):
        if str(row.get(key) or "").strip():
            score += 1
    if _as_mapping(row.get("opening_hours")):
        score += 1
    amenities = _as_mapping(row.get("amenities"))
    if any(bool(v) for v in amenities.values()):
        score += 1
    if row.get("has_media"):
        score += 1
    return score


def _rank_tuple(item: Mapping[str, Any]) -> tuple:
    tier_rank = {TIER_A: 0, TIER_B: 1, TIER_C: 2}.get(str(item.get("tier") or TIER_C), 2)
    distance = item.get("distance_km")
    distance_key = float(distance) if distance is not None else 10**9
    has_48h = 0 if int(item.get("sessions_48h") or 0) > 0 else 1
    completeness = -int(item.get("completeness") or 0)
    return (tier_rank, distance_key, has_48h, completeness, int(item["id"]))


_MONTHS_PREP_RU = (
    "январе", "феврале", "марте", "апреле", "мае", "июне",
    "июле", "августе", "сентябре", "октябре", "ноябре", "декабре",
)

_SHOP_SERVICE_LABELS = tuple((key, AMENITY_LABELS_RU[key]) for key in SHOP_SERVICE_KEYS)


def _place_line(item: Mapping[str, Any]) -> str:
    """Строка ленты для места без сеансов (магазин, зал): что тут есть и когда открыто.

    Вопрос «когда сеанс» у магазина неверный: расписания у него не бывает.
    Говорим то, что знаем: услуги и часы.
    """
    bits: list[str] = []
    if normalize_venue_type(item.get("venue_type")) == VENUE_TYPE_SHOP:
        amenities = _as_mapping(item.get("amenities"))
        services = [label for key, label in _SHOP_SERVICE_LABELS if amenities.get(key) is True]
        if services:
            # Строка ленты — одна строка: три главные услуги, остальное — на карточке.
            head = " · ".join(services[:3])
            rest = len(services) - 3
            bits.append(f"{head} · ещё {rest}" if rest > 0 else head)
    hours = _as_mapping(item.get("opening_hours"))
    groups = hours_groups(hours)
    if len(groups) == 1 and groups[0][1]:
        bits.append(f"ежедневно {groups[0][1][0]}–{groups[0][1][1]}")
    elif groups:
        today_intervals = intervals_for_weekday(hours, _today_minsk().weekday())
        if today_intervals:
            bits.append(f"сегодня {format_intervals_ru(today_intervals)}")
        else:
            bits.append("сегодня выходной")
    rental_close = normalize_hhmm(hours.get("rental_close"))
    if rental_close:
        bits.append(f"прокат до {rental_close}")
    if hours.get("free_entry") is True:
        bits.append("вход бесплатно")
    amenities = _as_mapping(item.get("amenities"))
    if amenities.get("skate_rental") is True and not rental_close:
        bits.append("прокат на месте")
    if not bits:
        # Не знаем часов — не говорим «уточняются» (TASK-276): есть телефон — как узнать, нет — молчим.
        if not sanitize_public_phone(item.get("phone")):
            return ""
        bits.append("часы — по телефону")
    line = " · ".join(bits)
    return line[:1].upper() + line[1:]


def _is_hockey_center(row: Mapping[str, Any]) -> bool:
    return _as_mapping(row.get("amenities")).get("hockey_center") is True


def _build_live(item: dict[str, Any], *, intent: str, today: date) -> dict[str, Any]:
    currency = item.get("currency_code") or "BYN"
    if _is_hockey_center(item):
        hours = _as_mapping(item.get("opening_hours"))
        text = str(hours.get("center_line") or "").strip() or _place_line(item)
        return {"kind": "place", "text": text, "currency_code": currency}
    mode = normalize_schedule_mode(item.get("schedule_mode"))
    # intent=ohm: те же live-строки, что у МК, но next_* уже из hockey_practice.
    skate_like = intent in (INTENT_SKATE, INTENT_OHM)
    if skate_like and mode == SCHEDULE_MODE_PHONE:
        if normalize_venue_type(item.get("venue_type")) in (VENUE_TYPE_ICE, VENUE_TYPE_OUTDOOR):
            return {"kind": "phone", "text": PHONE_LINE, "currency_code": currency}
    if skate_like and mode == SCHEDULE_MODE_SEASON_CLOSED:
        if normalize_venue_type(item.get("venue_type")) in (VENUE_TYPE_ICE, VENUE_TYPE_OUTDOOR):
            reopen = item.get("reopen_date")
            if isinstance(reopen, datetime):
                reopen = reopen.date()
            return {
                "kind": "season_closed",
                "text": season_closed_user_line(
                    reopen_date=reopen,
                    note=item.get("schedule_mode_note"),
                ),
                "currency_code": currency,
            }
    if intent == INTENT_SKATE and normalize_venue_type(item.get("venue_type")) not in (
        VENUE_TYPE_ICE,
        VENUE_TYPE_OUTDOOR,
    ):
        # TASK-146: у зала и магазина нет массового катания — у них «что и когда открыто».
        return {"kind": "place", "text": _place_line(item), "currency_code": currency}
    if (
        skate_like
        and not item.get("next_session_id")
        and not is_in_season(item.get("season_start_month"), item.get("season_end_month"), today.month)
    ):
        # Q-014: вне сезона каток остаётся в ленте (он существует, и его страница в поиске)
        # и говорит правду — «закрыт до ноября».
        start = item.get("season_start_month")
        text = (
            f"Сезон закрыт · откроется в {_MONTHS_PREP_RU[int(start) - 1]}" if start else "Сезон закрыт"
        )
        return {"kind": "closed", "text": text, "currency_code": currency}
    if skate_like:
        if not item.get("next_session_id"):
            return {
                "kind": "unknown",
                "text": "",
                "currency_code": currency,
            }
        local_date = item["next_local_date"]
        if isinstance(local_date, datetime):
            local_date = local_date.date()
        hhmm = _hhmm(item.get("next_starts_at_local")) or ""
        session_currency = item.get("next_currency_code") or currency
        price = _format_price_minor(item.get("next_price_adult_minor"), session_currency)
        more = max(0, int(item.get("future_session_count") or 0) - 1)
        from src.application.session_load import public_seat_label

        seats_label = public_seat_label(
            item.get("next_capacity_note"),
            checked_at=item.get("next_capacity_checked_at"),
            starts_at=item.get("next_starts_at_utc"),
            now=datetime.now(timezone.utc),
        )
        parts = [f"{_date_label(local_date, today)} {format_clock(hhmm)}".strip()]
        if price:
            parts.append(price)
        if more:
            word = _plural_ru(more, "сеанс", "сеанса", "сеансов")
            parts.append(f"ещё {more} {word}")
        return {
            "kind": "session",
            # TASK-146: «Позвать» на карточке ленты зовёт на этот самый сеанс.
            "session_id": int(item["next_session_id"]),
            # Q-006: сеанс вне выбранного окна — ближайший из того, что есть.
            "outside_window": bool(item.get("outside_window")),
            "text": " · ".join(parts),
            "local_date": local_date.isoformat() if hasattr(local_date, "isoformat") else str(local_date),
            "starts_at_local": hhmm,
            "price_adult_minor": item.get("next_price_adult_minor"),
            "price_child_minor": item.get("next_price_child_minor"),
            "price_rental_minor": item.get("next_price_rental_minor"),
            "currency_code": session_currency,
            "more_count": more,
            "schedule_basis": item.get("next_schedule_basis") or "live",
            **({"seats_label": seats_label} if seats_label else {}),
        }
    if intent == INTENT_COACH:
        trainers = int(item.get("trainer_count") or 0)
        slots = int(item.get("free_slots") or 0)
        t_word = _plural_ru(trainers, "тренер", "тренера", "тренеров")
        s_word = _plural_ru(slots, "свободный слот", "свободных слота", "свободных слотов")
        return {
            "kind": "trainers",
            "text": f"{trainers} {t_word} · {slots} {s_word} на неделе",
            "trainer_count": trainers,
            "free_slots": slots,
            "currency_code": currency,
        }
    groups = int(item.get("open_groups_count") or 0)
    g_word = _plural_ru(groups, "группа с набором", "группы с набором", "групп с набором")
    return {
        "kind": "groups",
        "text": f"{groups} {g_word}",
        "open_groups_count": groups,
        "currency_code": currency,
    }


def _public_list_item(item: dict[str, Any], *, intent: str, today: date) -> dict[str, Any]:
    hero = item.get("hero")
    thumb = None
    card = None
    if isinstance(hero, Mapping):
        variants = hero.get("variants") or {}
        if isinstance(variants, Mapping):
            thumb = variants.get("thumb") or variants.get("card")
            # TASK-090: карточка «Льда» показывает кадр во всю ширину. thumb — 320px,
            # на 390pt при DPR2 это мыло, поэтому список отдаёт ещё и card (800px).
            card = variants.get("card") or variants.get("hero") or thumb
    live = _build_live(item, intent=intent, today=today)
    freshness = item.get("_freshness") or _schedule_freshness(item)
    venue_type = normalize_venue_type(item.get("venue_type"))
    amenities = _as_mapping(item.get("amenities"))
    city_name = str(item.get("city_name") or "").strip()
    slug = str(item.get("slug") or "").strip()
    public_path = place_path(city_name=city_name, slug=slug) if city_name and slug else None
    payload: dict[str, Any] = {
        "id": item["id"],
        "slug": item.get("slug"),
        "city_id": item["city_id"],
        "city_name": city_name or None,
        "public_path": public_path,
        "name": item["name"],
        "district": item.get("district"),
        "address": item.get("address"),
        "latitude": item.get("latitude"),
        "longitude": item.get("longitude"),
        "on_map": item.get("latitude") is not None and item.get("longitude") is not None,
        "distance_km": item.get("distance_km"),
        # Тип едет в списке, потому что от него зависят и бейдж, и CTA строки:
        # «Открыть карточку катка» на зале — ровно то, что мы и чиним.
        "venue_type": venue_type,
        "venue_chip": venue_type_chip(venue_type),
        # TASK-148: иконка типа — плашка бесфотошной карточки. Клиент словаря
        # типов не держит (см. src/shared/venue_types.py), иконку шлём готовой.
        "venue_icon": venue_type_icon(venue_type),
        "venue_cta": venue_card_cta(venue_type),
        "tier": item["tier"],
        "thumb": thumb,
        "card": card,
        "currency_code": item.get("currency_code"),
        "live": live,
        "live_line": live.get("text"),
        # TASK-146: та же свежесть расписания, что в карточке (schedule_stale и др.).
        "freshness": freshness,
        # TASK-180: у очень устаревшего расписания карточка просит «уточните по телефону» —
        # только если телефон действительно есть (он и так публичный в карточке места).
        "phone": sanitize_public_phone(item.get("phone")),
        **schedule_mode_public_fields(item),
        # TASK-379: сколько сеансов этого намерения ещё не началось сегодня
        # (пояс арены). Прошедшие уже отсекает session_sql. Поле в конце, чтобы
        # порядок прежних ключей не сдвинулся.
        "sessions_left_today": max(0, int(item.get("sessions_left_today") or 0)),
    }
    if venue_type == VENUE_TYPE_SHOP:
        payload["shop_services"] = [k for k in SHOP_SERVICE_KEYS if amenities.get(k) is True]
        payload["shop_disciplines"] = [k for k in SHOP_DISCIPLINE_KEYS if amenities.get(k) is True]
        payload["opening_hours"] = _as_mapping(item.get("opening_hours"))
        # Бренды магазина: примерный ассортимент из data/catalog/shops-<город>.json.
        attach_shop_brands(payload)
    if _is_hockey_center(item):
        hours = _as_mapping(item.get("opening_hours"))
        badge = str(hours.get("center_badge") or "").strip()
        if badge:
            payload["center_badge"] = badge
        payload["opening_hours"] = hours
    return payload


def _arena_list_sql(session_sql: str) -> str:
    """Список арен: session_sql = МК (_CURRENT) или ОХМ (_OHM)."""
    today_local = _arena_local_today_expr("ap.timezone")
    return f"""
SELECT
    a.id, a.city_id, a.name, a.address, a.latitude, a.longitude, a.venue_type,
    a.is_active, a.is_confirmed, a.created_by_trainer_id,
    p.slug, p.district, p.timezone, p.short_description, p.phone, p.website_url,
    p.tickets_url,
    p.social_urls, p.opening_hours, p.season_start_month, p.season_end_month,
    p.schedule_mode, p.reopen_date, p.schedule_mode_note,
    p.amenities, p.status, p.verified_at, p.updated_at AS profile_updated_at,
    c.country, c.is_active AS city_is_active, c.name AS city_name,
    nxt.id AS next_session_id,
    nxt.kind AS next_kind,
    nxt.starts_at_utc AS next_starts_at_utc,
    nxt.local_date AS next_local_date,
    nxt.starts_at_local AS next_starts_at_local,
    nxt.price_adult_minor AS next_price_adult_minor,
    nxt.price_child_minor AS next_price_child_minor,
    nxt.price_rental_minor AS next_price_rental_minor,
    nxt.currency_code AS next_currency_code,
    nxt.schedule_basis AS next_schedule_basis,
    nxt.capacity_note AS next_capacity_note,
    nxt.capacity_checked_at AS next_capacity_checked_at,
    nxw.id AS win_session_id,
    nxw.kind AS win_kind,
    nxw.starts_at_utc AS win_starts_at_utc,
    nxw.local_date AS win_local_date,
    nxw.starts_at_local AS win_starts_at_local,
    nxw.price_adult_minor AS win_price_adult_minor,
    nxw.price_child_minor AS win_price_child_minor,
    nxw.price_rental_minor AS win_price_rental_minor,
    nxw.currency_code AS win_currency_code,
    nxw.schedule_basis AS win_schedule_basis,
    nxw.capacity_note AS win_capacity_note,
    nxw.capacity_checked_at AS win_capacity_checked_at,
    COALESCE(sa.future_count, 0) AS future_session_count,
    COALESCE(sa.sessions_left_today, 0) AS sessions_left_today,
    COALESCE(sa.sessions_48h, 0) AS sessions_48h,
    sa.max_observed_at AS sessions_observed_at,
    COALESCE(ipj.is_enabled, false) AS ice_job_enabled,
    ipj.last_ok_at AS ice_last_ok_at,
    ipj.config AS ice_job_config,
    ipj.created_at AS ice_job_created_at,
    COALESCE(tc.trainer_count, 0) AS trainer_count,
    COALESCE(fs.free_slots, 0) AS free_slots,
    COALESCE(og.open_groups, 0) AS open_groups_count,
    EXISTS (
        SELECT 1 FROM media m
        WHERE m.owner_type = 'arena' AND m.owner_id = a.id AND m.status = 'published'
    ) AS has_media
FROM arenas a
LEFT JOIN arena_profiles p ON p.arena_id = a.id
JOIN cities c ON c.id = a.city_id
LEFT JOIN LATERAL (
    SELECT s.id, s.kind, s.starts_at_utc, s.local_date, s.starts_at_local,
           s.price_adult_minor, s.price_child_minor, s.price_rental_minor, s.currency_code,
           s.schedule_basis, s.capacity_note, s.capacity_checked_at
    FROM ice_sessions s
    WHERE s.arena_id = a.id AND {session_sql}
    ORDER BY s.starts_at_utc
    LIMIT 1
) nxt ON true
-- TASK-146 (Q-006): ближайший сеанс внутри выбранного окна времени («сегодня вечером»,
-- «выходные»). Без окна границы — «сейчас … +1 год», и nxw совпадает с nxt.
LEFT JOIN LATERAL (
    SELECT s.id, s.kind, s.starts_at_utc, s.local_date, s.starts_at_local,
           s.price_adult_minor, s.price_child_minor, s.price_rental_minor, s.currency_code,
           s.schedule_basis, s.capacity_note, s.capacity_checked_at
    FROM ice_sessions s
    WHERE s.arena_id = a.id AND {session_sql}
      AND s.starts_at_utc >= :win_from AND s.starts_at_utc < :win_to
    ORDER BY s.starts_at_utc
    LIMIT 1
) nxw ON true
LEFT JOIN (
    SELECT s.arena_id,
           COUNT(*)::int AS future_count,
           COUNT(*) FILTER (WHERE s.local_date = {today_local})::int AS sessions_left_today,
           COUNT(*) FILTER (WHERE s.starts_at_utc <= :now48)::int AS sessions_48h,
           MAX(s.observed_at) AS max_observed_at
    FROM ice_sessions s
    LEFT JOIN arena_profiles ap ON ap.arena_id = s.arena_id
    WHERE {session_sql}
    GROUP BY s.arena_id, ap.timezone
) sa ON sa.arena_id = a.id
-- TASK-146: источник расписания арены (одно задание на арену) — для честного
-- флага schedule_stale: парсер есть, но давно не читал сайт успешно.
LEFT JOIN ice_parser_jobs ipj ON ipj.arena_id = a.id
LEFT JOIN (
    -- ta.is_public matters: the catalog's arena filter requires it (list_active_with_details),
    -- so counting hidden links here promised trainers the filter would never show (TASK-140).
    SELECT ta.arena_id, COUNT(DISTINCT t.id)::int AS trainer_count
    FROM trainer_arenas ta
    JOIN trainers t ON t.id = ta.trainer_id
      AND {CATALOG_LISTED_SQL}
    WHERE ta.is_public = true
    GROUP BY ta.arena_id
) tc ON tc.arena_id = a.id
LEFT JOIN (
    SELECT COALESCE(s.arena_id, t.primary_arena_id) AS arena_id, COUNT(*)::int AS free_slots
    FROM slots s
    JOIN trainers t ON t.id = s.trainer_id
      AND {CATALOG_LISTED_SQL}
    WHERE s.status = 'available'
      AND s.slot_date >= CURRENT_DATE AND s.slot_date <= CURRENT_DATE + 13
      AND ((s.slot_date + s.start_time) AT TIME ZONE :slot_tz) > :now
    GROUP BY COALESCE(s.arena_id, t.primary_arena_id)
) fs ON fs.arena_id = a.id
LEFT JOIN (
    SELECT tg.arena_id, COUNT(*)::int AS open_groups
    FROM training_groups tg
    JOIN trainers t ON t.id = tg.trainer_id
      AND {CATALOG_LISTED_SQL}
    WHERE tg.status = :tg_st AND tg.catalog_visible = true
      AND (
        SELECT COUNT(*)::int FROM training_group_members m
        WHERE m.training_group_id = tg.id AND m.status IN ('active', 'trial')
      ) < tg.max_members
    GROUP BY tg.arena_id
) og ON og.arena_id = a.id
-- TASK-177: the one public visibility rule (active+confirmed arena, active city in
-- the discovery countries, published profile, trainer-created arenas need a photo).
-- Before, this list ignored cities.is_active: a deactivated city kept its cards.
WHERE {PUBLIC_ARENA_VISIBLE_SQL}
"""


_LIST_SQL = _arena_list_sql(_CURRENT_SESSION_SQL)
_LIST_SQL_OHM = _arena_list_sql(_OHM_SESSION_SQL)

# Одна карточка. Агрегаты списка (_LIST_SQL: все ice_sessions / slots / trainer_arenas)
# здесь коррелированы с a.id — просмотр /p/ не пересчитывает каталог.
# Видимость — тот же PUBLIC_ARENA_VISIBLE_SQL, без второй копии правила.
_ONE_ARENA_SQL = f"""
SELECT
    a.id, a.city_id, a.name, a.address, a.latitude, a.longitude, a.venue_type,
    p.slug, p.district, p.timezone, p.short_description, p.phone, p.website_url,
    p.tickets_url,
    p.social_urls, p.opening_hours, p.season_start_month, p.season_end_month,
    p.schedule_mode, p.reopen_date, p.schedule_mode_note,
    p.amenities, p.visit_info, p.status, p.verified_at, p.updated_at AS profile_updated_at,
    c.country, c.name AS city_name,
    ass.source_url AS schedule_source_url, ass.source_kind AS schedule_source_kind,
    ass.fetch_mode AS schedule_fetch_mode,
    COALESCE((
        SELECT COUNT(*)::int FROM ice_sessions s
        WHERE s.arena_id = a.id AND {_CURRENT_SESSION_SQL}
    ), 0) AS future_session_count,
    COALESCE((
        SELECT COUNT(*) FILTER (
            WHERE s.local_date = {_arena_local_today_expr("p.timezone")}
        )::int
        FROM ice_sessions s
        WHERE s.arena_id = a.id AND {_CURRENT_SESSION_SQL}
    ), 0) AS sessions_left_today,
    (
        SELECT MAX(s.observed_at) FROM ice_sessions s
        WHERE s.arena_id = a.id AND {_CURRENT_SESSION_SQL}
    ) AS sessions_observed_at,
    (
        SELECT MIN(s.valid_until) FROM ice_sessions s
        WHERE s.arena_id = a.id AND {_CURRENT_SESSION_SQL}
    ) AS sessions_valid_until,
    COALESCE(ipj.is_enabled, false) AS ice_job_enabled,
    ipj.last_ok_at AS ice_last_ok_at,
    ipj.config AS ice_job_config,
    ipj.created_at AS ice_job_created_at,
    COALESCE((
        SELECT COUNT(DISTINCT t.id)::int
        FROM trainer_arenas ta
        JOIN trainers t ON t.id = ta.trainer_id AND {CATALOG_LISTED_SQL}
        WHERE ta.arena_id = a.id AND ta.is_public = true
    ), 0) AS trainer_count,
    EXISTS (
        SELECT 1 FROM media m
        WHERE m.owner_type = 'arena' AND m.owner_id = a.id AND m.status = 'published'
    ) AS has_media
FROM arenas a
LEFT JOIN arena_profiles p ON p.arena_id = a.id
JOIN cities c ON c.id = a.city_id
LEFT JOIN ice_parser_jobs ipj ON ipj.arena_id = a.id
LEFT JOIN arena_schedule_sources ass ON ass.arena_id = a.id
WHERE a.id = :arena_id
  AND {PUBLIC_ARENA_VISIBLE_SQL}
LIMIT 1
"""

_ARENA_IDS_BY_SLUG_SQL = f"""
SELECT a.id
FROM arenas a
LEFT JOIN arena_profiles p ON p.arena_id = a.id
JOIN cities c ON c.id = a.city_id
WHERE {PUBLIC_ARENA_VISIBLE_SQL}
  AND p.slug = :slug
"""


def _sanitize_public_profile_fields(data: dict[str, Any]) -> None:
    """In-place: strip dossier loader markers before any public Ice / API payload."""
    data["district"] = sanitize_public_district(data.get("district"))
    data["opening_hours"] = sanitize_opening_hours_for_public(_as_mapping(data.get("opening_hours")))
    data["schedule_mode_note"] = scrub_dossier_leaks_from_public_text(str(data.get("schedule_mode_note") or ""))
    # «О катке» на place page — short_description целиком; ops-фразы (HTML-таблица…) вырезаем.
    data["short_description"] = scrub_dossier_leaks_from_public_text(
        str(data.get("short_description") or "") or None
    )


def _row_to_arena_dict(row: Mapping[str, Any]) -> dict[str, Any]:
    country = row.get("country")
    has_future = int(row.get("future_session_count") or 0) > 0
    data = dict(row)
    data["opening_hours"] = _as_mapping(row.get("opening_hours"))
    _sanitize_public_profile_fields(data)
    data["social_urls"] = _as_mapping(row.get("social_urls"))
    data["amenities"] = _as_mapping(row.get("amenities"))
    data["visit_info"] = _as_mapping(row.get("visit_info"))
    data["currency_code"] = currency_for_country(country)
    data["has_media"] = bool(row.get("has_media"))
    data["tier"] = compute_data_tier(
        has_future_public_ice=has_future,
        profile_complete=profile_is_complete(data),
    )
    data["completeness"] = _completeness_score(data)
    data["sessions_48h"] = int(row.get("sessions_48h") or 0)
    data["future_session_count"] = int(row.get("future_session_count") or 0)
    data["sessions_left_today"] = max(0, int(row.get("sessions_left_today") or 0))
    data["trainer_count"] = int(row.get("trainer_count") or 0)
    data["visit"] = visit_view(data, has_trainers=data["trainer_count"] > 0)
    data["free_slots"] = int(row.get("free_slots") or 0)
    data["open_groups_count"] = int(row.get("open_groups_count") or 0)
    return data


def _window_params(window: TimeWindow | None, now: datetime) -> dict[str, datetime]:
    """Границы окна для nxw. Без окна — «сейчас … +1 год»: nxw совпадает с nxt."""
    if window is None:
        return {"win_from": now, "win_to": now + timedelta(days=366)}
    return {"win_from": window.starts_at, "win_to": window.ends_at}


async def _load_ice_arena_rows(
    session: AsyncSession,
    *,
    city_id: int | None,
    bbox: tuple[float, float, float, float] | None,
    intent: str,
    now: datetime,
    window: TimeWindow | None = None,
    arena_ids: list[int] | None = None,
) -> list[dict[str, Any]]:
    params: dict[str, Any] = {
        "now": now,
        "now48": now + timedelta(hours=48),
        "st": STATUS_ACTIVE,
        "slot_tz": NOTIFICATION_TZ,
        "tg_st": TG_RECRUITING,
        "published": ARENA_PROFILE_STATUS_PUBLISHED,
        "ice_countries": ice_discovery_countries(),
        **_window_params(window, now),
    }
    where = []
    if city_id is not None:
        where.append("a.city_id = :city_id")
        params["city_id"] = int(city_id)
    if bbox is not None:
        min_lat, min_lon, max_lat, max_lon = bbox
        where.append(
            "a.latitude IS NOT NULL AND a.longitude IS NOT NULL "
            "AND a.latitude BETWEEN :min_lat AND :max_lat "
            "AND a.longitude BETWEEN :min_lon AND :max_lon"
        )
        params.update(min_lat=min_lat, max_lat=max_lat, min_lon=min_lon, max_lon=max_lon)
    sql = _LIST_SQL_OHM if intent == INTENT_OHM else _LIST_SQL
    if where:
        sql = sql + " AND " + " AND ".join(where)
    if arena_ids:
        sql = sql + " AND a.id = ANY(:arena_ids)"
        params["arena_ids"] = [int(i) for i in arena_ids]
    result = await session.execute(text(sql), params)
    return [_row_to_arena_dict(row) for row in result.mappings()]


CITY_SELECTION_PAGE_SIZE = 12
_SERVICE_SELECTION_FETCH_CAP = 60

_OPEN_STATE_ORDER = {"open": 0, "soon": 1, "closed": 2, "unknown": 3}

_FILTER_GROUP_ICE = frozenset({VENUE_TYPE_ICE, VENUE_TYPE_OUTDOOR})
_FILTER_GROUP_GYM = frozenset({VENUE_TYPE_GYM, VENUE_TYPE_CHOREO, VENUE_TYPE_POOL})


def _hhmm_in_interval(hhmm: str, open_: str, close: str) -> bool:
    if close > open_:
        return open_ <= hhmm < close
    return hhmm >= open_ or hhmm < close


def _window_bounds(window: TimeWindow | Mapping[str, Any] | None) -> tuple[datetime | None, datetime | None]:
    if window is None:
        return None, None
    if isinstance(window, TimeWindow):
        return window.starts_at, window.ends_at
    if window.get("from") and window.get("to"):
        return datetime.fromisoformat(str(window["from"])), datetime.fromisoformat(str(window["to"]))
    return None, None


def compute_service_open_state(
    opening_hours: Mapping[str, Any] | None,
    *,
    now: datetime,
    timezone_name: str | None = None,
) -> dict[str, str]:
    """Статус «открыто сейчас» для подборки услуг (заточка/прокат)."""
    tz = ZoneInfo(str(timezone_name or NOTIFICATION_TZ))
    local = now.astimezone(tz)
    if not has_known_hours(opening_hours):
        return {"state": "unknown", "label": ""}
    intervals = intervals_for_weekday(opening_hours, local.weekday())
    if not intervals:
        tomorrow = intervals_for_weekday(opening_hours, (local.weekday() + 1) % 7)
        if tomorrow:
            return {"state": "closed", "label": f"откроется завтра в {tomorrow[0][0]}"}
        return {"state": "closed", "label": "сегодня закрыто"}
    hhmm = local.strftime("%H:%M")
    for open_, close in intervals:
        if _hhmm_in_interval(hhmm, open_, close):
            close_t = datetime.strptime(close, "%H:%M").time()
            close_dt = datetime.combine(local.date(), close_t, tzinfo=tz)
            if close <= open_ and hhmm >= open_:
                close_dt += timedelta(days=1)
            minutes_left = int((close_dt - local).total_seconds() // 60)
            if minutes_left <= 60:
                return {"state": "soon", "label": f"до {close} · закрывается"}
            return {"state": "open", "label": f"до {close}"}
    for open_, _close in intervals:
        if hhmm < open_:
            return {"state": "closed", "label": "сегодня закрыто"}
    tomorrow = intervals_for_weekday(opening_hours, (local.weekday() + 1) % 7)
    if tomorrow:
        return {"state": "closed", "label": f"откроется завтра в {tomorrow[0][0]}"}
    return {"state": "closed", "label": "сегодня закрыто"}


def city_selection_venue_types(raw: str | None) -> set[str] | None:
    """``t=ice|shop|gym`` → множество venue_type; без ``t`` — ``None``.

    ``None`` — «чип не выбран», не «включая магазины». Список мест сам прячет
    ``DEFAULT_HIDDEN_VENUE_TYPES``, как лента каталога: магазин приходит
    только по явному ``t=shop``.
    """
    value = (raw or "").strip().lower()
    if not value:
        return None
    if value == "ice":
        return set(_FILTER_GROUP_ICE)
    if value == "gym":
        return set(_FILTER_GROUP_GYM)
    if value in VENUE_TYPE_KEYS:
        return {value}
    return None


async def list_city_selection_places(
    session: AsyncSession,
    *,
    city_id: int,
    venue_types: set[str] | None,
    page: int,
    now: datetime | None = None,
    service_keys: tuple[str, ...] | list[str] | None = None,
) -> dict[str, Any]:
    """Публичные места города одной страницей: фиксированное число SQL, не зависит от total."""
    from src.shared.ice_discovery_scope import PUBLIC_ARENA_VISIBLE_SQL, public_scope_params

    now = now or datetime.now(timezone.utc)
    page = max(1, int(page or 1))
    offset = (page - 1) * CITY_SELECTION_PAGE_SIZE
    scope = public_scope_params()
    if service_keys:
        keys = tuple(str(k) for k in service_keys if k)
        month = now.astimezone(ZoneInfo(NOTIFICATION_TZ)).month
        params: dict[str, Any] = {
            "city_id": int(city_id),
            "now": now,
            "st": STATUS_ACTIVE,
            SHARPENING_MONTH_PARAM: month,
            **scope,
        }
        if is_sharpening_section_keys(keys):
            where_sql = SHARPENING_SECTION_SQL
        elif is_skate_rental_keys(keys):
            where_sql = f"{PUBLIC_ARENA_VISIBLE_SQL} AND {SKATE_RENTAL_SQL}"
        else:
            params["svc_keys"] = list(keys)
            where_sql = f"""{PUBLIC_ARENA_VISIBLE_SQL}
              AND EXISTS (
                  SELECT 1 FROM unnest(CAST(:svc_keys AS text[])) k
                  WHERE (p.amenities ->> k) = 'true'
              )
            """
        visible = f"""
            FROM arenas a
            LEFT JOIN arena_profiles p ON p.arena_id = a.id
            JOIN cities c ON c.id = a.city_id
            WHERE a.city_id = :city_id AND {where_sql}
        """
        total = int((await session.execute(text(f"SELECT COUNT(*)::int {visible}"), params)).scalar_one())
        id_rows = (
            await session.execute(
                text(f"SELECT a.id {visible} ORDER BY a.name, a.id LIMIT {_SERVICE_SELECTION_FETCH_CAP}"),
                params,
            )
        ).scalars().all()
        arena_ids = [int(i) for i in id_rows]
        rows: list[dict[str, Any]] = []
        if arena_ids:
            loaded = await _load_ice_arena_rows(
                session, city_id=int(city_id), bbox=None, intent=INTENT_SKATE, now=now, arena_ids=arena_ids
            )
            by_id = {int(r["id"]): r for r in loaded}
            rows = [by_id[i] for i in arena_ids if i in by_id]
            await attach_arena_media_payloads(session, rows)
        today = _today_minsk()
        items: list[dict[str, Any]] = []
        for row in rows:
            payload = _public_list_item(row, intent=INTENT_SKATE, today=today)
            oh = sanitize_opening_hours_for_public(_as_mapping(row.get("opening_hours")))
            amenities = _as_mapping(row.get("amenities"))
            payload["opening_hours"] = oh
            payload["amenity_keys"] = [k for k in SHOP_SERVICE_KEYS if amenities.get(k) is True]
            payload["open_state"] = compute_service_open_state(
                oh, now=now, timezone_name=str(row.get("timezone") or NOTIFICATION_TZ)
            )
            items.append(payload)
        open_now_count = sum(1 for i in items if (i.get("open_state") or {}).get("state") in ("open", "soon"))
        items.sort(
            key=lambda i: (
                _OPEN_STATE_ORDER.get(str((i.get("open_state") or {}).get("state") or "unknown"), 9),
                str(i.get("name") or "").casefold(),
            )
        )
        pages = max(1, (total + CITY_SELECTION_PAGE_SIZE - 1) // CITY_SELECTION_PAGE_SIZE)
        start = (page - 1) * CITY_SELECTION_PAGE_SIZE
        page_items = items[start : start + CITY_SELECTION_PAGE_SIZE]
        return {
            "items": page_items,
            "total": total,
            "page": page,
            "pages": pages,
            "page_size": CITY_SELECTION_PAGE_SIZE,
            "filter_chips": [],
            "venue_type_facets": {},
            "open_now_count": open_now_count,
        }

    type_clause = ""
    params: dict[str, Any] = {
        "city_id": int(city_id),
        "lim": CITY_SELECTION_PAGE_SIZE,
        "off": offset,
        "now": now,
        "st": STATUS_ACTIVE,
        **scope,
    }
    if venue_types:
        type_clause = " AND COALESCE(a.venue_type, 'ice') = ANY(:venue_types)"
        params["venue_types"] = sorted(venue_types)
    else:
        # TASK-217: подборка «все места» = лента без чипа. Магазин только по своему чипу.
        type_clause = " AND COALESCE(a.venue_type, 'ice') <> ALL(:hidden_venue_types)"
        params["hidden_venue_types"] = sorted(DEFAULT_HIDDEN_VENUE_TYPES)

    count_sql = f"""
        SELECT COUNT(*)::int
        FROM arenas a
        LEFT JOIN arena_profiles p ON p.arena_id = a.id
        JOIN cities c ON c.id = a.city_id
        WHERE a.city_id = :city_id AND {PUBLIC_ARENA_VISIBLE_SQL}
          AND {_NOT_HOCKEY_CENTER_SQL}{type_clause}
    """
    facet_sql = f"""
        SELECT COALESCE(a.venue_type, 'ice') AS vt, COUNT(*)::int AS n
        FROM arenas a
        LEFT JOIN arena_profiles p ON p.arena_id = a.id
        JOIN cities c ON c.id = a.city_id
        WHERE a.city_id = :city_id AND {PUBLIC_ARENA_VISIBLE_SQL}
          AND {_NOT_HOCKEY_CENTER_SQL}
        GROUP BY 1
    """
    # Сначала места с будущими сеансами (ближайший — выше), потом остальные по алфавиту.
    ids_sql = f"""
        SELECT a.id
        FROM arenas a
        LEFT JOIN arena_profiles p ON p.arena_id = a.id
        JOIN cities c ON c.id = a.city_id
        LEFT JOIN LATERAL (
            SELECT MIN(s.starts_at_utc) AS next_at
            FROM ice_sessions s
            WHERE s.arena_id = a.id AND {_CURRENT_SESSION_SQL}
        ) nx ON true
        WHERE a.city_id = :city_id AND {PUBLIC_ARENA_VISIBLE_SQL}
          AND {_NOT_HOCKEY_CENTER_SQL}{type_clause}
        ORDER BY (nx.next_at IS NULL), nx.next_at, a.name, a.id
        LIMIT :lim OFFSET :off
    """
    total = int((await session.execute(text(count_sql), params)).scalar_one())
    facet_rows = (await session.execute(text(facet_sql), params)).mappings().all()
    id_rows = (await session.execute(text(ids_sql), params)).scalars().all()
    arena_ids = [int(i) for i in id_rows]
    rows: list[dict[str, Any]] = []
    if arena_ids:
        loaded = await _load_ice_arena_rows(
            session, city_id=int(city_id), bbox=None, intent=INTENT_SKATE, now=now, arena_ids=arena_ids
        )
        by_id = {int(r["id"]): r for r in loaded}
        rows = [by_id[i] for i in arena_ids if i in by_id]
        await attach_arena_media_payloads(session, rows)
    today = _today_minsk()
    items = [_public_list_item(row, intent=INTENT_SKATE, today=today) for row in rows]
    facet_seed = [{"venue_type": r["vt"]} for r in facet_rows for _ in range(int(r["n"]))]
    facets = _venue_type_facets(facet_seed)
    filter_chips: list[dict[str, Any]] = []
    ice_n = sum(int(r["n"]) for r in facet_rows if r["vt"] in _FILTER_GROUP_ICE)
    shop_n = sum(int(r["n"]) for r in facet_rows if r["vt"] == VENUE_TYPE_SHOP)
    gym_n = sum(int(r["n"]) for r in facet_rows if r["vt"] in _FILTER_GROUP_GYM)
    if ice_n:
        filter_chips.append({"key": "ice", "label": "Лёд", "count": ice_n})
    if shop_n:
        filter_chips.append({"key": "shop", "label": "Магазины", "count": shop_n})
    if gym_n:
        filter_chips.append({"key": "gym", "label": "Залы", "count": gym_n})
    pages = max(1, (total + CITY_SELECTION_PAGE_SIZE - 1) // CITY_SELECTION_PAGE_SIZE)
    return {
        "items": items,
        "total": total,
        "page": page,
        "pages": pages,
        "page_size": CITY_SELECTION_PAGE_SIZE,
        "filter_chips": filter_chips,
        "venue_type_facets": facets,
    }


async def list_city_ohm_places(
    session: AsyncSession,
    *,
    city_id: int,
    page: int = 1,
    now: datetime | None = None,
    window: TimeWindow | Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Катки города с будущим hockey_practice. Не расширяет intent=skate."""
    from src.shared.ice_discovery_scope import PUBLIC_ARENA_VISIBLE_SQL, public_scope_params

    now = now or datetime.now(timezone.utc)
    page = max(1, int(page or 1))
    offset = (page - 1) * CITY_SELECTION_PAGE_SIZE
    win_from, win_to = _window_bounds(window)
    window_clause = ""
    params: dict[str, Any] = {
        "city_id": int(city_id),
        "lim": CITY_SELECTION_PAGE_SIZE,
        "off": offset,
        "now": now,
        "st": STATUS_ACTIVE,
        **public_scope_params(),
    }
    if win_from is not None and win_to is not None:
        window_clause = " AND s.starts_at_utc >= :win_from AND s.starts_at_utc < :win_to"
        params["win_from"] = win_from
        params["win_to"] = win_to
    visible = f"""
        FROM arenas a
        LEFT JOIN arena_profiles p ON p.arena_id = a.id
        JOIN cities c ON c.id = a.city_id
        WHERE a.city_id = :city_id
          AND {PUBLIC_ARENA_VISIBLE_SQL}
          AND {_NOT_HOCKEY_CENTER_SQL}
          AND EXISTS (
              SELECT 1 FROM ice_sessions s
              WHERE s.arena_id = a.id AND {_OHM_SESSION_SQL}{window_clause}
          )
    """
    order_by = f"""
        (
            SELECT MIN(s.starts_at_utc)
            FROM ice_sessions s
            WHERE s.arena_id = a.id AND {_OHM_SESSION_SQL}{window_clause}
        ),
        a.name,
        a.id
    """
    total = int((await session.execute(text(f"SELECT COUNT(*)::int {visible}"), params)).scalar_one())
    id_rows = (
        await session.execute(
            text(f"SELECT a.id {visible} ORDER BY {order_by} LIMIT :lim OFFSET :off"),
            params,
        )
    ).scalars().all()
    arena_ids = [int(i) for i in id_rows]
    rows: list[dict[str, Any]] = []
    if arena_ids:
        loaded = await _load_ice_arena_rows(
            session, city_id=int(city_id), bbox=None, intent=INTENT_OHM, now=now, arena_ids=arena_ids
        )
        by_id = {int(r["id"]): r for r in loaded}
        rows = [by_id[i] for i in arena_ids if i in by_id]
        await attach_arena_media_payloads(session, rows)
    today = _today_minsk()
    items = [_public_list_item(row, intent=INTENT_OHM, today=today) for row in rows]
    pages = max(1, (total + CITY_SELECTION_PAGE_SIZE - 1) // CITY_SELECTION_PAGE_SIZE)
    return {
        "items": items,
        "total": total,
        "page": page,
        "pages": pages,
        "page_size": CITY_SELECTION_PAGE_SIZE,
        "filter_chips": [],
        "venue_type_facets": {},
    }


async def city_ohm_window_counts(
    session: AsyncSession,
    *,
    city_id: int,
    now: datetime | None = None,
) -> dict[str, int]:
    """Число будущих сеансов ОХМ по окнам today/tomorrow/weekend и всего."""
    from src.shared.ice_discovery_scope import PUBLIC_ARENA_VISIBLE_SQL, public_scope_params

    now = now or datetime.now(timezone.utc)
    tw_today = resolve_window("today", now)
    tw_tomorrow = resolve_window("tomorrow", now)
    tw_weekend = resolve_window("weekend", now)
    params: dict[str, Any] = {
        "city_id": int(city_id),
        "now": now,
        "st": STATUS_ACTIVE,
        **public_scope_params(),
    }
    filters: list[str] = []
    if tw_today:
        params["today_from"] = tw_today.starts_at
        params["today_to"] = tw_today.ends_at
        filters.append("s.starts_at_utc >= :today_from AND s.starts_at_utc < :today_to")
    if tw_tomorrow:
        params["tomorrow_from"] = tw_tomorrow.starts_at
        params["tomorrow_to"] = tw_tomorrow.ends_at
        filters.append("s.starts_at_utc >= :tomorrow_from AND s.starts_at_utc < :tomorrow_to")
    if tw_weekend:
        params["weekend_from"] = tw_weekend.starts_at
        params["weekend_to"] = tw_weekend.ends_at
        filters.append("s.starts_at_utc >= :weekend_from AND s.starts_at_utc < :weekend_to")
    today_filter = filters[0] if len(filters) > 0 else "false"
    tomorrow_filter = filters[1] if len(filters) > 1 else "false"
    weekend_filter = filters[2] if len(filters) > 2 else "false"
    row = (
        await session.execute(
            text(f"""
                SELECT
                    COUNT(*) FILTER (WHERE {today_filter})::int AS today,
                    COUNT(*) FILTER (WHERE {tomorrow_filter})::int AS tomorrow,
                    COUNT(*) FILTER (WHERE {weekend_filter})::int AS weekend,
                    COUNT(*)::int AS all
                FROM ice_sessions s
                JOIN arenas a ON a.id = s.arena_id
                LEFT JOIN arena_profiles p ON p.arena_id = a.id
                JOIN cities c ON c.id = a.city_id
                WHERE a.city_id = :city_id
                  AND {PUBLIC_ARENA_VISIBLE_SQL}
                  AND {_NOT_HOCKEY_CENTER_SQL}
                  AND {_OHM_SESSION_SQL}
                """),
            params,
        )
    ).mappings().one()
    return {
        "today": int(row["today"] or 0),
        "tomorrow": int(row["tomorrow"] or 0),
        "weekend": int(row["weekend"] or 0),
        "all": int(row["all"] or 0),
    }


async def city_hockey_center_count(session: AsyncSession, *, city_id: int) -> int:
    """Видимые хоккейные центры города. Это места, не сеансы ОХМ."""
    from src.shared.ice_discovery_scope import PUBLIC_ARENA_VISIBLE_SQL, public_scope_params

    value = (
        await session.execute(
            text(
                f"""
                SELECT COUNT(*)::int
                FROM arenas a
                LEFT JOIN arena_profiles p ON p.arena_id = a.id
                JOIN cities c ON c.id = a.city_id
                WHERE a.city_id = :city_id
                  AND {PUBLIC_ARENA_VISIBLE_SQL}
                  AND (p.amenities->>'hockey_center') = 'true'
                """
            ),
            {"city_id": int(city_id), **public_scope_params()},
        )
    ).scalar_one()
    return int(value or 0)


async def city_selection_session_counts(
    session: AsyncSession,
    *,
    city_id: int,
    venue_types: set[str] | None,
    window: Mapping[str, Any] | None,
    now: datetime,
) -> dict[int, int]:
    """Сеансы всей подборки одним запросом: ``{arena_id: сколько сеансов}``.

    Подборка — не страница: превью в чате обещает «15 катков · 10 сеансов» по всему
    городу, а на странице видно 12 карточек; окно ``?w=`` сужает счёт так же, как сам
    список. Фильтр — тот же, что у ``list_city_selection_places``.

    Возвращаем по местам, а не суммой: счёт обязан совпадать с тем, что человек видит
    в карточках.
    """
    params: dict[str, Any] = {
        "city_id": int(city_id),
        "now": now,
        "st": STATUS_ACTIVE,
        **public_scope_params(),
    }
    if venue_types:
        type_clause = " AND COALESCE(a.venue_type, 'ice') = ANY(:venue_types)"
        params["venue_types"] = sorted(venue_types)
    else:
        type_clause = " AND COALESCE(a.venue_type, 'ice') <> ALL(:hidden_venue_types)"
        params["hidden_venue_types"] = sorted(DEFAULT_HIDDEN_VENUE_TYPES)
    window_clause = ""
    if window and window.get("from") and window.get("to"):
        window_clause = " AND s.starts_at_utc >= :win_from AND s.starts_at_utc < :win_to"
        params["win_from"] = datetime.fromisoformat(str(window["from"]))
        params["win_to"] = datetime.fromisoformat(str(window["to"]))
    rows = (
        await session.execute(
            text(f"""
                SELECT s.arena_id, COUNT(*)::int AS n
                FROM ice_sessions s
                JOIN arenas a ON a.id = s.arena_id
                LEFT JOIN arena_profiles p ON p.arena_id = a.id
                JOIN cities c ON c.id = a.city_id
                WHERE a.city_id = :city_id AND {PUBLIC_ARENA_VISIBLE_SQL}{type_clause}{window_clause}
                  AND {_CURRENT_SESSION_SQL}
                GROUP BY s.arena_id
                """),
            params,
        )
    ).mappings()
    return {int(row["arena_id"]): int(row["n"] or 0) for row in rows}


async def list_ice_discovery_cities(session: AsyncSession) -> list[dict[str, Any]]:
    """Active cities that have public skate sessions and/or catalog trainers.

    Empty cities stay out of the Ice picker so a switch never lands on a fake map.
    """
    now = datetime.now(timezone.utc)
    rows = (
        await session.execute(
            text(
                f"""
                SELECT c.id, c.name, c.sort_order, c.country,
                       (
                           SELECT COUNT(*)::int
                           FROM arenas a
                           LEFT JOIN arena_profiles p ON p.arena_id = a.id
                           WHERE a.city_id = c.id
                             AND a.is_active AND a.is_confirmed
                             AND (p.status IS NULL OR p.status = :published)
                             AND EXISTS (
                                 SELECT 1 FROM ice_sessions s
                                 WHERE s.arena_id = a.id
                                   AND {_CURRENT_SESSION_SQL}
                             )
                       ) AS skate_count,
                       (
                           SELECT COUNT(*)::int
                           FROM arenas a
                           LEFT JOIN arena_profiles p ON p.arena_id = a.id
                           WHERE a.city_id = c.id
                             AND a.is_active AND a.is_confirmed
                             AND (p.status IS NULL OR p.status = :published)
                             AND EXISTS (
                                 SELECT 1 FROM ice_sessions s
                                 WHERE s.arena_id = a.id
                                   AND {_OHM_SESSION_SQL}
                             )
                       ) AS ohm_count,
                       (
                           SELECT COUNT(*)::int
                           FROM arenas a
                           LEFT JOIN arena_profiles p ON p.arena_id = a.id
                           WHERE a.city_id = c.id
                             AND a.is_active AND a.is_confirmed
                             AND (p.status IS NULL OR p.status = :published)
                             AND (p.amenities->>'hockey_center') = 'true'
                             AND (a.created_by_trainer_id IS NULL OR EXISTS (
                                 SELECT 1 FROM media m
                                 WHERE m.owner_type = 'arena' AND m.owner_id = a.id
                                   AND m.status = 'published'
                             ))
                       ) AS center_count,
                       (
                           SELECT COUNT(*)::int
                           FROM trainers t
                           WHERE {CATALOG_LISTED_SQL}
                             AND EXISTS (
                                 SELECT 1 FROM trainer_cities tc
                                 WHERE tc.trainer_id = t.id AND tc.city_id = c.id
                             )
                       ) AS trainer_count,
                       (
                           SELECT COUNT(*)::int
                           FROM arenas a
                           LEFT JOIN arena_profiles p ON p.arena_id = a.id
                           WHERE a.city_id = c.id
                             AND a.is_active AND a.is_confirmed
                             AND a.latitude IS NOT NULL AND a.longitude IS NOT NULL
                             AND (p.status IS NULL OR p.status = :published)
                             AND (a.created_by_trainer_id IS NULL OR EXISTS (
                                 SELECT 1 FROM media m
                                 WHERE m.owner_type = 'arena' AND m.owner_id = a.id
                                   AND m.status = 'published'
                             ))
                       ) AS map_rink_count,
                       (
                           -- TASK-146: город, где пока есть только магазины без координат
                           -- (до геокодинга), тоже должен быть в выборе — иначе его места
                           -- недостижимы ни из списка, ни по диплинку.
                           SELECT COUNT(*)::int
                           FROM arenas a
                           LEFT JOIN arena_profiles p ON p.arena_id = a.id
                           WHERE a.city_id = c.id
                             AND a.is_active AND a.is_confirmed
                             AND (p.status IS NULL OR p.status = :published)
                             AND (a.created_by_trainer_id IS NULL OR EXISTS (
                                 SELECT 1 FROM media m
                                 WHERE m.owner_type = 'arena' AND m.owner_id = a.id
                                   AND m.status = 'published'
                             ))
                       ) AS place_count,
                       (
                           -- Сегмент «Магазины» на вкладке «Тренеры» не получает
                           -- venue_type_facets от arenas — клиенту нужен shop_count города.
                           SELECT COUNT(*)::int
                           FROM arenas a
                           LEFT JOIN arena_profiles p ON p.arena_id = a.id
                           WHERE a.city_id = c.id
                             AND a.is_active AND a.is_confirmed
                             AND (p.status IS NULL OR p.status = :published)
                             AND COALESCE(a.venue_type, 'ice') = :shop_venue
                             AND (a.created_by_trainer_id IS NULL OR EXISTS (
                                 SELECT 1 FROM media m
                                 WHERE m.owner_type = 'arena' AND m.owner_id = a.id
                                   AND m.status = 'published'
                             ))
                       ) AS shop_count,
                       (
                           SELECT AVG(a.latitude)
                           FROM arenas a
                           LEFT JOIN arena_profiles p ON p.arena_id = a.id
                           WHERE a.city_id = c.id
                             AND a.is_active AND a.is_confirmed
                             AND a.latitude IS NOT NULL AND a.longitude IS NOT NULL
                             AND (p.status IS NULL OR p.status = :published)
                             AND (a.created_by_trainer_id IS NULL OR EXISTS (
                                 SELECT 1 FROM media m
                                 WHERE m.owner_type = 'arena' AND m.owner_id = a.id
                                   AND m.status = 'published'
                             ))
                       ) AS latitude,
                       (
                           SELECT AVG(a.longitude)
                           FROM arenas a
                           LEFT JOIN arena_profiles p ON p.arena_id = a.id
                           WHERE a.city_id = c.id
                             AND a.is_active AND a.is_confirmed
                             AND a.latitude IS NOT NULL AND a.longitude IS NOT NULL
                             AND (p.status IS NULL OR p.status = :published)
                             AND (a.created_by_trainer_id IS NULL OR EXISTS (
                                 SELECT 1 FROM media m
                                 WHERE m.owner_type = 'arena' AND m.owner_id = a.id
                                   AND m.status = 'published'
                             ))
                       ) AS longitude,
                       (
                           SELECT MIN(a.latitude)
                           FROM arenas a
                           LEFT JOIN arena_profiles p ON p.arena_id = a.id
                           WHERE a.city_id = c.id
                             AND a.is_active AND a.is_confirmed
                             AND a.latitude IS NOT NULL AND a.longitude IS NOT NULL
                             AND (p.status IS NULL OR p.status = :published)
                             AND (a.created_by_trainer_id IS NULL OR EXISTS (
                                 SELECT 1 FROM media m
                                 WHERE m.owner_type = 'arena' AND m.owner_id = a.id
                                   AND m.status = 'published'
                             ))
                       ) AS min_latitude,
                       (
                           SELECT MAX(a.latitude)
                           FROM arenas a
                           LEFT JOIN arena_profiles p ON p.arena_id = a.id
                           WHERE a.city_id = c.id
                             AND a.is_active AND a.is_confirmed
                             AND a.latitude IS NOT NULL AND a.longitude IS NOT NULL
                             AND (p.status IS NULL OR p.status = :published)
                             AND (a.created_by_trainer_id IS NULL OR EXISTS (
                                 SELECT 1 FROM media m
                                 WHERE m.owner_type = 'arena' AND m.owner_id = a.id
                                   AND m.status = 'published'
                             ))
                       ) AS max_latitude,
                       (
                           SELECT MIN(a.longitude)
                           FROM arenas a
                           LEFT JOIN arena_profiles p ON p.arena_id = a.id
                           WHERE a.city_id = c.id
                             AND a.is_active AND a.is_confirmed
                             AND a.latitude IS NOT NULL AND a.longitude IS NOT NULL
                             AND (p.status IS NULL OR p.status = :published)
                             AND (a.created_by_trainer_id IS NULL OR EXISTS (
                                 SELECT 1 FROM media m
                                 WHERE m.owner_type = 'arena' AND m.owner_id = a.id
                                   AND m.status = 'published'
                             ))
                       ) AS min_longitude,
                       (
                           SELECT MAX(a.longitude)
                           FROM arenas a
                           LEFT JOIN arena_profiles p ON p.arena_id = a.id
                           WHERE a.city_id = c.id
                             AND a.is_active AND a.is_confirmed
                             AND a.latitude IS NOT NULL AND a.longitude IS NOT NULL
                             AND (p.status IS NULL OR p.status = :published)
                             AND (a.created_by_trainer_id IS NULL OR EXISTS (
                                 SELECT 1 FROM media m
                                 WHERE m.owner_type = 'arena' AND m.owner_id = a.id
                                   AND m.status = 'published'
                             ))
                       ) AS max_longitude
                FROM cities c
                WHERE c.is_active AND c.country = ANY(:ice_countries)
                ORDER BY c.sort_order, c.id
                """
            ),
            {
                "published": ARENA_PROFILE_STATUS_PUBLISHED,
                "st": STATUS_ACTIVE,
                "now": now,
                "ice_countries": ice_discovery_countries(),
                "shop_venue": VENUE_TYPE_SHOP,
            },
        )
    ).mappings()
    items = []
    for row in rows:
        skate_count = int(row["skate_count"] or 0)
        ohm_count = int(row["ohm_count"] or 0)
        center_count = int(row["center_count"] or 0)
        trainer_count = int(row["trainer_count"] or 0)
        map_rink_count = int(row["map_rink_count"] or 0)
        place_count = int(row["place_count"] or 0)
        shop_count = int(row["shop_count"] or 0)
        if skate_count <= 0 and trainer_count <= 0 and map_rink_count <= 0 and place_count <= 0:
            continue
        lat = row["latitude"]
        lon = row["longitude"]
        min_lat = row["min_latitude"]
        max_lat = row["max_latitude"]
        min_lon = row["min_longitude"]
        max_lon = row["max_longitude"]
        bounds = None
        if map_rink_count > 0 and None not in (min_lat, max_lat, min_lon, max_lon):
            bounds = {
                "min_lat": float(min_lat),
                "max_lat": float(max_lat),
                "min_lon": float(min_lon),
                "max_lon": float(max_lon),
            }
        items.append(
            {
                "id": int(row["id"]),
                "name": row["name"],
                "sort_order": row["sort_order"],
                "country": row["country"],
                "skate_count": skate_count,
                "ohm_count": ohm_count,
                "center_count": center_count,
                "trainer_count": trainer_count,
                "map_rink_count": map_rink_count,
                "place_count": place_count,
                "shop_count": shop_count,
                "latitude": float(lat) if lat is not None else None,
                "longitude": float(lon) if lon is not None else None,
                "bounds": bounds,
            }
        )
    return items


async def _count_city_sharpening_section(
    session: AsyncSession, *, city_id: int, month: int
) -> int:
    """Сколько мест откроет раздел «Заточка» в городе.

    Нужен, когда загруженный срез уже не город целиком (bbox): цифра на чипе
    не должна сжиматься вместе с картой. Сам предикат — ``SHARPENING_SECTION_SQL``.
    """
    scope = public_scope_params()
    return int(
        (
            await session.execute(
                text(
                    f"""
                    SELECT COUNT(*)::int
                    FROM arenas a
                    LEFT JOIN arena_profiles p ON p.arena_id = a.id
                    JOIN cities c ON c.id = a.city_id
                    WHERE a.city_id = :city_id AND {SHARPENING_SECTION_SQL}
                    """
                ),
                {"city_id": int(city_id), SHARPENING_MONTH_PARAM: int(month), **scope},
            )
        ).scalar_one()
    )


async def list_public_ice_arenas(
    session: AsyncSession,
    *,
    city_id: int | None = None,
    bbox: str | None = None,
    near: str | None = None,
    intent: str | None = None,
    venue_type: str | None = None,
    season: str | None = None,
    limit: int = DEFAULT_LIST_LIMIT,
    cursor: str | None = None,
    when: str | None = None,
    day: str | None = None,
    service_keys: tuple[str, ...] | list[str] | None = None,
    hockey_segment: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    intent_value = parse_intent(intent)
    segment = (hockey_segment or "").strip().lower()
    if segment not in ("", "ohm", "centers"):
        raise IcePublicQueryError("seg must be ohm or centers")
    season_filter = parse_season_filter(season)
    venue_filter = parse_venue_type_filter(venue_type)
    bbox_box = parse_bbox(bbox)
    near_pt = parse_near(near)
    if city_id is None and bbox_box is None and near_pt is None:
        raise IcePublicQueryError("city_id, bbox or near is required")
    cap = max(1, min(int(limit or DEFAULT_LIST_LIMIT), MAX_LIST_LIMIT))
    offset = 0
    if cursor:
        try:
            offset = max(0, int(cursor))
        except ValueError as exc:
            raise IcePublicQueryError("cursor must be an integer offset") from exc
    now = now or datetime.now(timezone.utc)
    # Окно времени — для сеансов льда: «где покататься» и ОХМ. У тренеров его нет.
    # Без when/day окно пустое: весь будущий hockey_practice, как на /c/?kind=ohm.
    window = (
        resolve_list_window(when, day, now)
        if intent_value in (INTENT_SKATE, INTENT_OHM)
        else None
    )
    rows = await _load_ice_arena_rows(
        session, city_id=city_id, bbox=bbox_box, intent=intent_value, now=now, window=window
    )
    # Полный загруженный срез: раздел «Заточка» берёт места отсюда, а не из чипа
    # «Покататься» (тот прячет магазины и хоккейные центры).
    catalog_rows = rows
    today = _today_minsk()
    outdoor_live = outdoor_live_flag(rows, today=today) if intent_value == INTENT_SKATE else False
    if window is not None:
        _apply_window(rows)
    if near_pt is not None:
        nlat, nlon = near_pt
        for row in catalog_rows:
            lat, lon = row.get("latitude"), row.get("longitude")
            if lat is None or lon is None:
                row["distance_km"] = None
            else:
                row["distance_km"] = haversine_km(nlat, nlon, float(lat), float(lon))
    else:
        for row in catalog_rows:
            row["distance_km"] = None
    sharpening_section = is_sharpening_section_keys(service_keys)
    if intent_value == INTENT_SKATE:
        # Центр по записи — не ответ на «где покататься». Фасеты ленты считаем без него.
        # В разделе «Заточка» он возвращается ниже, если у него заточка или профилирование.
        rows = [r for r in rows if not _is_hockey_center(r)]
    if intent_value == INTENT_OHM and segment == "centers":
        rows = [r for r in rows if _is_hockey_center(r)]
    elif intent_value == INTENT_OHM:
        # Только катки с будущим ОХМ; МК-лента (intent=skate) сюда не заходит.
        rows = [r for r in rows if int(r.get("future_session_count") or 0) > 0 and not _is_hockey_center(r)]
    # Фасеты считаем до фильтра типа, но без закрытого сезона: «Все места» и «Лёд»
    # — только то, чем можно пользоваться сейчас. «Зимой» — отдельный счётчик.
    month = today.month
    season_facet_count = sum(1 for r in rows if _is_closed_season_row(r, month=month))
    # TASK-343: зимние точки (катки и коробки) живут в том же фасете «Зимой»; карточки фронт берёт у /api/public/winter.
    winter_points = 0
    if city_id is not None:
        from src.shared.config import Settings

        if Settings().seasonal_rinks_enabled:
            from src.application import winter_public

            winter_points = (await winter_public.city_summary(session, int(city_id), now=now))["total"]
    usable_rows = [r for r in rows if not _is_closed_season_row(r, month=month)]
    facets = _venue_type_facets(usable_rows)
    # Шапка (типы мест) считает места, которыми можно пользоваться сейчас.
    # Фильтр «Зимой» меняет только ленту, не эти числа.
    # «Заточка» — отдельный счёт по всему городу: чип «Магазины» и ОХМ не должны
    # подменять его своим срезом.
    header_rows = usable_rows
    if venue_filter:
        header_rows = [
            r for r in header_rows if normalize_venue_type(r.get("venue_type")) in venue_filter
        ]
    else:
        header_rows = [
            r
            for r in header_rows
            if normalize_venue_type(r.get("venue_type")) not in DEFAULT_HIDDEN_VENUE_TYPES
        ]
    # Bbox режет загруженные строки, а чип «Заточка» считает город. Без bbox
    # загруженный срез и есть город (или вся область bbox без города).
    if city_id is not None and bbox_box is not None:
        service_count = await _count_city_sharpening_section(
            session, city_id=int(city_id), month=month
        )
    else:
        service_count = sum(
            1 for r in catalog_rows if row_in_sharpening_section(r, month=month)
        )
    if sharpening_section:
        rows = [r for r in catalog_rows if row_in_sharpening_section(r, month=month)]
    elif season_filter == "winter":
        rows = [r for r in rows if _is_closed_season_row(r, month=month)]
        if venue_filter:
            rows = [r for r in rows if normalize_venue_type(r.get("venue_type")) in venue_filter]
    else:
        rows = header_rows
        if is_skate_rental_keys(service_keys):
            rows = [r for r in rows if row_in_skate_rental(r)]
        elif service_keys:
            rows = [r for r in rows if _row_has_any_amenity(r, service_keys)]
    if window is not None and season_filter != "winter":
        # Сначала то, что есть в выбранном окне; остальное — ниже, с честной подписью.
        # Закрытый сезон в это окно не ставим: сеанса у него нет.
        rows.sort(key=lambda r: (0 if r.get("window_hit") else 1, *_rank_tuple(r)))
    else:
        rows.sort(key=_rank_tuple)
    page = rows[offset : offset + cap]
    await attach_arena_media_payloads(session, page)
    items = [_public_list_item(row, intent=intent_value, today=today) for row in page]
    next_cursor = str(offset + cap) if offset + cap < len(rows) else None
    from src.application.city_picks import for_you
    from src.application.ice_company.flag import feature_enabled

    return {
        "items": items,
        "for_you": await for_you(session, int(city_id), now=now) if city_id is not None else [],
        "ice_company": bool(city_id and feature_enabled()),

        "total": len(rows),
        "intent": intent_value,
        "venue_type": sorted(venue_filter) if venue_filter else None,
        "venue_type_facets": facets,
        "season_facet": {"key": "winter", "count": season_facet_count + winter_points, **({"winter_points": winter_points} if winter_points else {})},
        "service_count": service_count,
        "next_cursor": next_cursor,
        # TASK-146 (Q-006): какое окно применено и сколько мест в нём реально есть.
        # hits == 0 — лента не пустая, а «в это время нет, вот ближайшее».
        "window": (
            {**window.as_payload(), "hits": sum(1 for r in rows if r.get("window_hit"))}
            if window is not None
            else None
        ),
        "outdoor_live": outdoor_live,
    }


_WEEKDAYS_SHORT_RU = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")
_MONTHS_SHORT_RU = ("янв", "фев", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "ноя", "дек")


def _human_day(local_date: date, today: date) -> str:
    """«Сегодня» / «Завтра» / «Сб, 4 окт» — для подписи в интерфейсе, не ISO."""
    if local_date in (today, today + timedelta(days=1)):
        return _date_label(local_date, today)
    return f"{_WEEKDAYS_SHORT_RU[local_date.weekday()]}, {local_date.day} {_MONTHS_SHORT_RU[local_date.month - 1]}"


async def _upcoming_ice_session_rows(
    session: AsyncSession, *, now: datetime, today: date
) -> list[Mapping[str, Any]]:
    """Будущие сеансы МК на две недели вперёд у видимых катков с координатами, по времени."""
    result = await session.execute(
        text(
            f"""
            SELECT s.id AS session_id, s.local_date, s.starts_at_local, s.starts_at_utc,
                   s.price_adult_minor, s.currency_code,
                   a.id AS arena_id, a.name AS arena_name, a.latitude, a.longitude,
                   p.slug AS arena_slug, c.name AS city_name
            FROM ice_sessions s
            JOIN arenas a ON a.id = s.arena_id
            LEFT JOIN arena_profiles p ON p.arena_id = a.id
            JOIN cities c ON c.id = a.city_id
            WHERE {_CURRENT_SESSION_SQL}
              AND {PUBLIC_ARENA_VISIBLE_SQL}
              AND {arena_schedule_mode_sql()} <> 'season_closed'
              AND a.latitude IS NOT NULL AND a.longitude IS NOT NULL
              AND s.local_date <= :horizon
            ORDER BY s.starts_at_utc
            """
        ),
        {
            "st": STATUS_ACTIVE,
            "now": now,
            "published": ARENA_PROFILE_STATUS_PUBLISHED,
            "ice_countries": ice_discovery_countries(),
            "horizon": today + timedelta(days=13),
        },
    )
    return list(result.mappings().all())


async def find_nearest_ice_now(
    session: AsyncSession, *, near: str, now: datetime | None = None
) -> dict[str, Any] | None:
    """
    «Лёд рядом сейчас» (TASK-146, Q-013): ближайший к человеку каток, где сегодня ещё
    будет массовое катание. Сегодня нигде — ближайший день, где лёд есть, и на нём —
    ближайший каток. Не тупик «сегодня ничего», а честный следующий шаг.
    """
    lat, lon = parse_near(near) or (None, None)
    if lat is None:
        raise IcePublicQueryError("near must be lat,lon")
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(ZoneInfo(NOTIFICATION_TZ)).date()
    rows = await _upcoming_ice_session_rows(session, now=now, today=today)
    if not rows:
        return None
    first_day = min(r["local_date"] for r in rows)
    day = today if any(r["local_date"] == today for r in rows) else first_day
    best: dict[str, Any] | None = None
    for r in rows:
        if r["local_date"] != day:
            continue
        dist = haversine_km(lat, lon, float(r["latitude"]), float(r["longitude"]))
        # Сеансы уже отсортированы по времени: на каждом катке берём ближайший по времени.
        if best is None or dist < best["distance_km"]:
            best = {**dict(r), "distance_km": dist}
    if best is None:
        return None
    local_date = best["local_date"]
    return {
        "arena_id": int(best["arena_id"]),
        "arena_name": best["arena_name"],
        "session_id": int(best["session_id"]),
        "local_date": local_date.isoformat(),
        "starts_at_local": _hhmm(best["starts_at_local"]),
        "day_label": _human_day(local_date, today),
        "is_today": local_date == today,
        "distance_km": best["distance_km"],
        "price": _format_price_minor(best["price_adult_minor"], best["currency_code"] or "BYN"),
    }


async def nearest_ice_alternatives(
    session: AsyncSession,
    *,
    lat: float,
    lon: float,
    exclude_arena_id: int,
    limit: int = 3,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Ближайшие катки с массовым катанием — для места, где его нет.

    На каждом катке — его ближайший сеанс. Сначала катки, где лёд ещё будет сегодня,
    потом остальные; внутри — по расстоянию.
    """
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(ZoneInfo(NOTIFICATION_TZ)).date()
    rows = await _upcoming_ice_session_rows(session, now=now, today=today)
    first: dict[int, Mapping[str, Any]] = {}
    for r in rows:
        arena_id = int(r["arena_id"])
        if arena_id != exclude_arena_id and r["arena_slug"] and arena_id not in first:
            first[arena_id] = r
    ranked = sorted(
        (
            (r["local_date"] != today, haversine_km(lat, lon, float(r["latitude"]), float(r["longitude"])), r)
            for r in first.values()
        ),
        key=lambda item: (item[0], item[1]),
    )
    out: list[dict[str, Any]] = []
    for _later, dist, r in ranked[:limit]:
        local_date = r["local_date"]
        out.append(
            {
                "arena_id": int(r["arena_id"]),
                "arena_name": r["arena_name"],
                "path": place_path(city_name=str(r["city_name"] or ""), slug=str(r["arena_slug"])),
                "session_id": int(r["session_id"]),
                "starts_at_local": _hhmm(r["starts_at_local"]),
                "day_label": _human_day(local_date, today),
                "is_today": local_date == today,
                "distance_km": dist,
            }
        )
    return out


_WINDOW_FIELDS = (
    ("win_session_id", "next_session_id"),
    ("win_kind", "next_kind"),
    ("win_starts_at_utc", "next_starts_at_utc"),
    ("win_local_date", "next_local_date"),
    ("win_starts_at_local", "next_starts_at_local"),
    ("win_price_adult_minor", "next_price_adult_minor"),
    ("win_price_child_minor", "next_price_child_minor"),
    ("win_price_rental_minor", "next_price_rental_minor"),
    ("win_currency_code", "next_currency_code"),
    ("win_schedule_basis", "next_schedule_basis"),
    ("win_capacity_note", "next_capacity_note"),
    ("win_capacity_checked_at", "next_capacity_checked_at"),
)


def outdoor_live_flag(rows: list[Mapping[str, Any]], *, today: date) -> bool:
    """Первый открытый каток в том же порядке, что лента ``venue_type=outdoor`` без окна.

    Хаб раньше спрашивал это отдельным ``limit=1``. Считать надо до ``_apply_window``:
    окно подменяет ``next_*``, а отдельный запрос окна не задавал.
    """
    month = today.month
    picked = [
        row
        for row in rows
        if not _is_hockey_center(row) and not _is_closed_season_row(row, month=month)
        and normalize_venue_type(row.get("venue_type")) == VENUE_TYPE_OUTDOOR
    ]
    if not picked:
        return False
    picked.sort(key=_rank_tuple)
    return _build_live(dict(picked[0]), intent=INTENT_SKATE, today=today).get("kind") == "session"


def _apply_window(rows: list[dict[str, Any]]) -> None:
    """Есть сеанс в окне — карточка показывает его; нет — ближайший вне окна, с пометкой."""
    for row in rows:
        hit = row.get("win_session_id") is not None
        row["window_hit"] = hit
        if hit:
            for src, dst in _WINDOW_FIELDS:
                row[dst] = row.get(src)
        elif row.get("next_session_id") is not None:
            row["outside_window"] = True


async def get_hub_ice_teaser(
    session: AsyncSession,
    *,
    city_id: int | None,
    near: tuple[float, float] | None = None,
    force_far: bool = False,
) -> dict[str, Any] | None:
    """Soonest future public_skate|open_ice slot in the session city, or None.

    Same MK filter as Ice tab intent=skate (tier A). Hub bootstrap uses this so
    home load stays one round-trip (called there with ``near=None`` — the
    honest-distance refinement below needs the visitor's coordinates, which
    aren't available on that first synchronous call; see the dedicated
    ``GET /client/hub/ice-teaser?near=`` route for the silent follow-up fetch).

    TASK-091. Два изменения против TASK-055:
      * без города клиента больше не отдаём None. Первый экран Главной обязан
        показать товар и новичку (AC-005), а город у него появляется только
        после первого выбора. Без city_id берём ближайший сеанс по стране —
        ровно то же, что делает вкладка «Лёд» своим pickFallbackCity;
      * отдаём кадр арены и название города: карточка на Главной — тот же
        объект, что карточка на «Льду», а не строка-тизер.

    ``near`` (lat, lon) only matters when ``city_id`` is None — a client with an
    explicit city gets that city's soonest session with no distance framing,
    unchanged. Without a city, this was always "closest upcoming session
    anywhere in the country" with zero regard for how far that actually is
    from the visitor (``distance_km`` used to be hardcoded ``None``) — honest
    when a client from Serbia/Russia opens the hub and sees a Minsk card. When
    ``near`` is given, we compute the real distance so the frontend can show
    an honest "not in your city yet, here's the nearest" card instead of one
    implying local relevance.

    ``force_far``: set by the caller when IP-country lookup (src/shared/ip_geo.py) already
    confidently placed the visitor outside every served market — skips the GPS-distance
    question entirely and marks the result ``far_confirmed`` so the frontend never has to ask
    for geolocation permission just to learn what IP already told us for free.
    """
    now = datetime.now(timezone.utc)
    params: dict[str, Any] = {
        "now": now,
        "st": STATUS_ACTIVE,
        "published": ARENA_PROFILE_STATUS_PUBLISHED,
        "ice_countries": ice_discovery_countries(),
    }
    city_filter = ""
    if city_id is not None:
        params["city_id"] = int(city_id)
        city_filter = "  AND a.city_id = :city_id\n"
    # TASK-180: флаг ``schedule_stale`` — для внутреннего использования. Сеансы арен
    # с давним прогоном (> 72 ч) показываем как обычно (решение владельца, TASK-243).
    from src.application.schedule_staleness import LEVEL_FRESH, load_arena_freshness, staleness_level

    job_arena_ids = (
        await session.execute(text("SELECT arena_id FROM ice_parser_jobs WHERE is_enabled"))
    ).scalars().all()
    job_fresh = await load_arena_freshness(session, job_arena_ids, now=now)
    stale_ids = {aid for aid, fr in job_fresh.items() if staleness_level(fr) != LEVEL_FRESH}
    # TASK-148 (AC-4): «Сегодня на льду» — вместе с тизером отдаём до 4 ближайших
    # сеансов (тизер — первый), чтобы хаб рисовал блок без нового эндпоинта и без
    # второго раунд-трипа. Раньше был LATERAL LIMIT 1 по аренам + внешний LIMIT 1:
    # теперь те же фильтры, но по сеансам и с лимитом 4.
    sql = f"""
SELECT
    a.id AS arena_id,
    p.slug AS arena_slug,
    a.name AS arena_name,
    p.district AS arena_district,
    a.city_id AS city_id,
    c.name AS city_name,
    a.latitude AS arena_latitude,
    a.longitude AS arena_longitude,
    a.venue_type AS venue_type,
    s.id AS session_id,
    s.kind,
    s.starts_at_utc,
    s.local_date,
    s.starts_at_local,
    s.price_adult_minor,
    s.currency_code,
    s.capacity_note,
    s.capacity_checked_at
FROM ice_sessions s
JOIN arenas a ON a.id = s.arena_id
LEFT JOIN arena_profiles p ON p.arena_id = a.id
JOIN cities c ON c.id = a.city_id
WHERE {_CURRENT_SESSION_SQL}
  AND {PUBLIC_ARENA_VISIBLE_SQL}
  AND {arena_schedule_mode_sql()} <> 'season_closed'
{city_filter}ORDER BY s.starts_at_utc, a.id
LIMIT 4
"""
    rows = (await session.execute(text(sql), params)).mappings().all()
    if not rows:
        return None
    row = rows[0]
    local_date = row["local_date"]
    starts_utc = row["starts_at_utc"]
    media_holder: dict[str, Any] = {"id": int(row["arena_id"])}
    await attach_arena_media_payloads(session, [media_holder])
    hero = media_holder.get("hero")
    thumb = None
    card = None
    if isinstance(hero, Mapping):
        variants = hero.get("variants") or {}
        if isinstance(variants, Mapping):
            thumb = variants.get("thumb") or variants.get("card")
            card = variants.get("card") or variants.get("hero") or thumb
    distance_km: float | None = None
    if city_id is None and near is not None:
        alat, alon = row["arena_latitude"], row["arena_longitude"]
        if alat is not None and alon is not None:
            nlat, nlon = near
            distance_km = haversine_km(nlat, nlon, float(alat), float(alon))
    from src.application.session_load import public_seat_label

    def _session_public_path(r: Mapping[str, Any]) -> str | None:
        slug = r.get("arena_slug")
        city_name = r.get("city_name")
        if city_name and slug:
            return place_path(city_name=str(city_name), slug=str(slug))
        return None

    sessions = [
        {
            "session_id": int(r["session_id"]),
            "arena_id": int(r["arena_id"]),
            "arena_slug": r["arena_slug"],
            "arena_name": r["arena_name"],
            "public_path": _session_public_path(r),
            "venue_type": normalize_venue_type(r["venue_type"]),
            "kind": r["kind"],
            "starts_at_utc": (
                r["starts_at_utc"].isoformat()
                if hasattr(r["starts_at_utc"], "isoformat")
                else str(r["starts_at_utc"])
            ),
            "local_date": (
                r["local_date"].isoformat()
                if hasattr(r["local_date"], "isoformat")
                else str(r["local_date"])
            ),
            "starts_at_local": _hhmm(r["starts_at_local"]),
            "price_adult_minor": r["price_adult_minor"],
            "currency_code": r["currency_code"],
            # TASK-180: > 6 ч без удачного прогона — хаб помечает «могло измениться».
            "schedule_stale": int(r["arena_id"]) in stale_ids,
            **(
                {"seats_label": label}
                if (
                    label := public_seat_label(
                        r.get("capacity_note"),
                        checked_at=r.get("capacity_checked_at"),
                        starts_at=r.get("starts_at_utc"),
                        now=now,
                    )
                )
                else {}
            ),
        }
        for r in rows
    ]
    teaser_public_path = _session_public_path(row)
    return {
        "arena_id": int(row["arena_id"]),
        "arena_slug": row["arena_slug"],
        "arena_name": row["arena_name"],
        "public_path": teaser_public_path,
        "arena_district": row["arena_district"],
        "city_id": int(row["city_id"]) if row["city_id"] is not None else None,
        "city_name": row["city_name"],
        "kind": row["kind"],
        "starts_at_utc": starts_utc.isoformat() if hasattr(starts_utc, "isoformat") else str(starts_utc),
        "local_date": local_date.isoformat() if hasattr(local_date, "isoformat") else str(local_date),
        "starts_at_local": _hhmm(row["starts_at_local"]),
        "price_adult_minor": row["price_adult_minor"],
        "currency_code": row["currency_code"],
        "thumb": thumb,
        "card": card,
        "distance_km": distance_km,
        "schedule_stale": int(row["arena_id"]) in stale_ids,
        **(
            {"seats_label": teaser_label}
            if (
                teaser_label := public_seat_label(
                    row.get("capacity_note"),
                    checked_at=row.get("capacity_checked_at"),
                    starts_at=row.get("starts_at_utc"),
                    now=now,
                )
            )
            else {}
        ),
        # TASK-148 (AC-4): id сеанса тизера + ближайшие сеансы (включая тизерный),
        # чтобы блок «Сегодня на льду» строил свои 2–3 строки из тех же live-данных.
        "session_id": int(row["session_id"]),
        "sessions": sessions,
        # True when the caller passed no client city_id at all (country-wide fallback,
        # not a real match) — the frontend uses this to decide whether it's worth asking
        # for geolocation to refine an honest distance (see GET /client/hub/ice-teaser).
        "is_country_fallback": city_id is None,
        # True only when the caller already confirmed (via IP) this visitor is outside every
        # served market — frontend must treat this exactly like a distance beyond the 150km
        # bar, without needing (or asking for) real coordinates.
        "far_confirmed": bool(force_far),
    }


_MERGE_CHAIN_MAX_HOPS = 5


async def resolve_merged_arena_id(session: AsyncSession, arena_id: int) -> int | None:
    """Canonical arena a retired duplicate was merged into (TASK-177), or ``None``.

    Follows ``arenas.merged_into_arena_id`` (a chain if a canonical was itself merged
    later), bounded so a bad cycle in data can never hang a public request.
    """
    current = int(arena_id)
    seen = {current}
    for _ in range(_MERGE_CHAIN_MAX_HOPS):
        nxt = (
            await session.execute(
                text("SELECT merged_into_arena_id FROM arenas WHERE id = :id"), {"id": current}
            )
        ).scalar()
        if nxt is None or int(nxt) in seen:
            break
        current = int(nxt)
        seen.add(current)
    return current if current != int(arena_id) else None


def _one_arena_params(now: datetime, *, arena_id: int) -> dict[str, Any]:
    return {
        "now": now,
        "st": STATUS_ACTIVE,
        "arena_id": int(arena_id),
        "ice_countries": list(ice_discovery_countries()),
    }


async def _visible_arena_ids_for_slug(
    session: AsyncSession, slug: str, *, city_id: int | None
) -> list[int]:
    """Id публично видимых арен с этим slug. Не больше двух: «один» или «неоднозначно»."""
    sql = _ARENA_IDS_BY_SLUG_SQL
    params: dict[str, Any] = {
        "slug": slug,
        "ice_countries": list(ice_discovery_countries()),
    }
    if city_id is not None:
        sql += " AND a.city_id = :slug_city_id"
        params["slug_city_id"] = int(city_id)
    sql += " ORDER BY a.id LIMIT 2"
    result = await session.execute(text(sql), params)
    return [int(row[0]) for row in result.fetchall()]


async def _load_one_public_arena(session: AsyncSession, arena_id: int) -> dict[str, Any] | None:
    now = datetime.now(timezone.utc)
    result = await session.execute(text(_ONE_ARENA_SQL), _one_arena_params(now, arena_id=arena_id))
    row = result.mappings().first()
    return _row_to_arena_dict(row) if row is not None else None


async def _load_arena_by_ref(
    session: AsyncSession, arena_ref: str, *, city_id: int | None = None
) -> dict[str, Any] | None:
    """Карточка по id (уникален глобально) или по slug.

    Slug уникален только внутри города: «Ледовая арена» встречается много раз.
    slug + город → карточка этого города. Голый slug (старые ссылки ``arena_<slug>``
    до TASK-146) → карточка, только если среди публично видимых арен
    (``PUBLIC_ARENA_VISIBLE_SQL``) он ровно один; 0 или >1 → ``None`` (404),
    а не «меньший id» — чужая карточка.

    Тело карточки всегда читается ``_ONE_ARENA_SQL`` по одному id. Список каталога
    (``_LIST_SQL``) сюда не подставляется: его агрегаты обходят все арены.
    """
    if arena_ref.isdigit():
        return await _load_one_public_arena(session, int(arena_ref))
    ids = await _visible_arena_ids_for_slug(session, arena_ref.strip(), city_id=city_id)
    if not ids or (len(ids) > 1 and city_id is None):
        return None
    return await _load_one_public_arena(session, ids[0])


def _schedule_freshness(
    row: Mapping[str, Any], *, sessions_observed_at: datetime | None = None, now: datetime | None = None
) -> dict[str, Any]:
    """TASK-146: schedule_observed_at / schedule_auto / schedule_stale из ice_parser_jobs.

    Контракт полей — docs/ops/ice-freshness-and-alerts.md.
    """
    # Локальный импорт: пакет src.ingestion при импорте тянет health → этот модуль.
    from src.ingestion.freshness import schedule_freshness_fields

    observed = sessions_observed_at
    if observed is None:
        observed = row.get("sessions_observed_at")
    config = row.get("ice_job_config")
    return schedule_freshness_fields(
        has_enabled_job=bool(row.get("ice_job_enabled")),
        last_ok_at=row.get("ice_last_ok_at"),
        sessions_observed_at=observed,
        config=config if isinstance(config, Mapping) else None,
        now=now or datetime.now(timezone.utc),
        created_at=row.get("ice_job_created_at"),
    )


def _freshness_payload(
    row: Mapping[str, Any], *, observed_at: datetime | None, valid_until: datetime | None
) -> dict[str, Any]:
    website = str(row.get("website_url") or "").strip() or None
    # «сайт катка» на зале — та же зашитая ледовость, что и в остальном копирайте.
    source_label = venue_site_label(row.get("venue_type")).lower() if website else None
    return {
        # schedule_observed_at / schedule_auto / schedule_stale (TASK-146)
        **_schedule_freshness(row, sessions_observed_at=observed_at),
        "schedule_valid_until": _iso(valid_until),
        "source_kind": "rink_website" if website else None,
        "source_label": source_label,
        "source_url": website,
        "verified_at": _iso(row.get("verified_at")),
        # Q-012: последняя правка карточки — источник «обновлено N назад» у мест без
        # расписания с сайта (магазин, зал). NULL — неизвестно, тогда о свежести молчим.
        "profile_updated_at": _iso(row.get("profile_updated_at")),
        # TASK-424: откуда админ берёт расписание (arena_schedule_sources) — ссылка штампа
        # «Проверено DD.MM на сайте катка». Только сайт и только если источник собирают.
        "schedule_site_url": _schedule_site_url(row),
    }


def _schedule_site_url(row: Mapping[str, Any]) -> str | None:
    """Сайт катка как источник расписания: kind=site и режим сбора не «none». Иначе ``None``."""
    from src.application.admin_ice_sources import detect_source_kind

    url = str(row.get("schedule_source_url") or "").strip()
    if not url or row.get("schedule_fetch_mode") in (None, "none"):
        return None
    kind = row.get("schedule_source_kind") or detect_source_kind(url)
    return url if kind == "site" else None


async def get_public_arena_card(
    session: AsyncSession, arena_ref: str, *, city_id: int | None = None
) -> dict[str, Any] | None:
    row = await _load_arena_by_ref(session, arena_ref, city_id=city_id)
    if row is None:
        return None
    await attach_arena_media_payloads(session, [row])
    season_start = row.get("season_start_month")
    season_end = row.get("season_end_month")
    city_name = str(row.get("city_name") or "").strip()
    slug = str(row.get("slug") or "").strip()
    public_path = place_path(city_name=city_name, slug=slug) if city_name and slug else None
    sanitized_phone = sanitize_public_phone(row.get("phone"))
    card: dict[str, Any] = {
        "id": row["id"],
        "slug": row.get("slug"),
        "city_id": row["city_id"],
        "city_name": row.get("city_name"),
        "public_path": public_path,
        "name": row["name"],
        "venue_type": normalize_venue_type(row.get("venue_type")),
        "venue_noun": venue_type_noun(row.get("venue_type")),
        "venue_chip": venue_type_chip(row.get("venue_type")),
        "venue_site_label": venue_site_label(row.get("venue_type")),
        # TASK-146: у места бывает массовое катание (каток или уличный лёд) — клиент
        # не решает это сам по строке типа, а берёт готовый ответ. Хоккейный центр со
        # льдом (Олимпик) — каток без массового катания: лёд только по записи.
        "has_skating": has_public_skating(row.get("venue_type")) and not _is_hockey_center(row),
        "district": row.get("district"),
        "address": row.get("address"),
        "latitude": row.get("latitude"),
        "longitude": row.get("longitude"),
        "timezone": row.get("timezone") or "Europe/Minsk",
        "short_description": row.get("short_description"),
        "phone": sanitized_phone,
        "website_url": row.get("website_url"),
        "tickets_url": public_http_url(row.get("tickets_url")),
        "social_urls": _as_mapping(row.get("social_urls")),
        "opening_hours": _as_mapping(row.get("opening_hours")),
        "season_start_month": season_start,
        "season_end_month": season_end,
        **schedule_mode_public_fields(row),
        "in_season": is_in_season(season_start, season_end, _today_minsk().month),
        "amenities": _as_mapping(row.get("amenities")),
        "visit_info": _as_mapping(row.get("visit_info")),
        "visit": row.get("visit") or visit_view(row, has_trainers=int(row.get("trainer_count") or 0) > 0),
        "contacts": {
            "phone": sanitized_phone,
            "website_url": row.get("website_url"),
            "social_urls": _as_mapping(row.get("social_urls")),
        },
        "hero": row.get("hero"),
        "gallery": row.get("gallery") or [],
        "tier": row["tier"],
        "currency_code": row.get("currency_code"),
        # TASK-146: публичная страница места говорит «здесь работают N тренеров».
        "trainer_count": int(row.get("trainer_count") or 0),
        "freshness": _freshness_payload(
            row,
            observed_at=row.get("sessions_observed_at"),
            valid_until=row.get("sessions_valid_until"),
        ),
    }
    _sanitize_public_profile_fields(card)
    from src.application.ice_company.flag import feature_enabled

    if feature_enabled():
        card["ice_company"] = True

    from src.application.arena_partners import partners_for_arena

    card["partners"] = partners_for_arena(int(row["id"]), today=_today_minsk())
    if card["venue_type"] == VENUE_TYPE_SHOP:
        attach_shop_brands(card)
    # TASK-329: когда каток обычно выкладывает расписание. Одна сборка на Mini App и сайт.
    from src.application.schedule_waves import schedule_card_fields

    card.update(await schedule_card_fields(session, int(row["id"]), tz_name=card["timezone"]))
    from src.application.arena_rating import public_ice_rating

    rating = await public_ice_rating(session, int(row["id"]))
    if rating:
        card["ice_rating"] = rating
    return card


def session_days_of_kind(days: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    """Оставить в днях только сеансы одного вида; пустые дни выбросить (один SQL на несколько видов)."""
    out: list[dict[str, Any]] = []
    for day in days:
        sessions = [s for s in day.get("sessions") or [] if s.get("kind") == kind]
        if sessions:
            out.append({**day, "sessions": sessions})
    return out


_PLACE_SESSION_KINDS = frozenset(
    {"public_skate", "open_ice", "hockey_practice", "figure_free", "family_skate"}
)


def _session_day_where(*, kinds: tuple[str, ...] | None, include_in_progress: bool) -> str:
    """Тот же предикат, что ``_CURRENT_SESSION_SQL``, пока вызывающий не просит иное.

    Страница места включает уже начавшийся сеанс и ОХМ. Списки каталога этот
    аргумент не передают и остаются на публичном катании.
    """
    if kinds is None and not include_in_progress:
        return _CURRENT_SESSION_SQL
    chosen = kinds or ("public_skate", "open_ice")
    if any(kind not in _PLACE_SESSION_KINDS for kind in chosen):
        raise ValueError("session kind")
    kind_sql = ", ".join(f"'{kind}'" for kind in chosen)
    time_sql = "s.ends_at_utc > :now" if include_in_progress else "s.starts_at_utc > :now"
    return (
        "s.status = :st"
        f" AND s.kind IN ({kind_sql})"
        f" AND {time_sql}"
        " AND (s.valid_until IS NULL OR s.valid_until >= :now)"
    )


async def public_arena_session_days(
    session: AsyncSession,
    arena_id: int,
    *,
    date_from: date,
    date_to: date,
    now: datetime | None = None,
    kinds: tuple[str, ...] | None = None,
    include_in_progress: bool = False,
) -> list[dict[str, Any]]:
    """Сеансы одной арены по дням. Арену заново не ищет — id уже известен."""
    moment = now if now is not None else datetime.now(timezone.utc)
    where = _session_day_where(kinds=kinds, include_in_progress=include_in_progress)
    result = await session.execute(
        text(
            f"""
            SELECT id, arena_id, kind, starts_at_utc, ends_at_utc, local_date, starts_at_local, ends_at_local,
                   price_adult_minor, price_child_minor, price_rental_minor, price_minor, currency_code,
                   price_note, session_label, age_note, capacity_note, capacity_checked_at, external_url,
                   status, recurrence_key,
                   source_id, observed_at, valid_until, confidence, schedule_basis, hall, price_tiers,
                   -- Вместимость зала для «свободно N из M» (TASK-333): остаток уже в capacity_note,
                   -- а «из скольких» знает только снимок кассы. Вместимость не меняется, свежесть не важна.
                   -- Если в карточке арены задано visit_info.seats_total — оно главнее кассы: у «Замка»
                   -- касса считает 115, а в зале 110.
                   CASE WHEN s.capacity_note IS NOT NULL THEN COALESCE(
                       (
                           SELECT (ap.visit_info->>'seats_total')::int FROM arena_profiles ap
                           WHERE ap.arena_id = s.arena_id
                             AND ap.visit_info->>'seats_total' ~ '^[0-9]{{1,4}}$'
                       ),
                       (
                           SELECT snap.capacity FROM ice_sales_snapshots snap
                           WHERE snap.arena_id = s.arena_id
                             AND snap.local_date = s.local_date
                             AND snap.starts_at_local = s.starts_at_local
                           ORDER BY snap.observed_at DESC
                           LIMIT 1
                       )
                   ) END AS seats_capacity
            FROM ice_sessions s
            WHERE s.arena_id = :aid
              AND {where}
              AND s.local_date >= :dfrom AND s.local_date <= :dto
            ORDER BY s.local_date, s.starts_at_local, s.id
            """
        ),
        {
            "aid": int(arena_id),
            "st": STATUS_ACTIVE,
            "now": moment,
            "dfrom": date_from,
            "dto": date_to,
        },
    )
    keys = [
        "id",
        "arena_id",
        "kind",
        "starts_at_utc",
        "ends_at_utc",
        "local_date",
        "starts_at_local",
        "ends_at_local",
        "price_adult_minor",
        "price_child_minor",
        "price_rental_minor",
        "price_minor",
        "currency_code",
        "price_note",
        "session_label",
        "age_note",
        "capacity_note",
        "capacity_checked_at",
        "external_url",
        "status",
        "recurrence_key",
        "source_id",
        "observed_at",
        "valid_until",
        "confidence",
        "schedule_basis",
        "hall",
        "price_tiers",
        "seats_capacity",
    ]
    by_date: dict[str, list[dict[str, Any]]] = {}
    from src.application.session_load import (
        enrich_sessions_with_typical_load,
        is_cash_seat_note,
        shown_capacity_note,
    )

    serialized: list[dict[str, Any]] = []
    for raw in result.fetchall():
        mapped = dict(zip(keys, raw, strict=True))
        checked_at = mapped.pop("capacity_checked_at")
        starts_at = mapped.get("starts_at_utc")
        capacity = mapped.pop("seats_capacity")
        ser = serialize_ice_session(mapped)
        if is_cash_seat_note(ser.get("capacity_note")):
            ser["capacity_note"] = shown_capacity_note(
                ser.get("capacity_note"),
                checked_at=checked_at,
                starts_at=starts_at,
                now=moment,
            )
        ser.pop("parser_key", None)
        if capacity:
            ser["seats_capacity"] = int(capacity)
        serialized.append(ser)
    await enrich_sessions_with_typical_load(session, serialized)
    for ser in serialized:
        day = ser["local_date"]
        by_date.setdefault(day, []).append(ser)
    return [{"local_date": d, "sessions": by_date[d]} for d in sorted(by_date)]


async def list_public_arena_sessions(
    session: AsyncSession,
    arena_ref: str,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    city_id: int | None = None,
) -> dict[str, Any] | None:
    row = await _load_arena_by_ref(session, arena_ref, city_id=city_id)
    if row is None:
        return None
    start = date_from or _today_minsk()
    end = date_to or (start + timedelta(days=14))
    if end < start:
        start, end = end, start
    days = await public_arena_session_days(session, int(row["id"]), date_from=start, date_to=end)
    ohm_days = await public_arena_session_days(
        session,
        int(row["id"]),
        date_from=start,
        date_to=end,
        kinds=("hockey_practice",),
        include_in_progress=True,
    )
    # Свободное фигурное и семейное массовое — свои вкладки на странице арены (СДЮШОР Минск);
    # в общие списки города и «Ближайший лёд» эти виды не попадают.
    extra_days = await public_arena_session_days(
        session,
        int(row["id"]),
        date_from=start,
        date_to=end,
        kinds=("figure_free", "family_skate"),
        include_in_progress=True,
    )
    figure_days = session_days_of_kind(extra_days, "figure_free")
    family_days = session_days_of_kind(extra_days, "family_skate")
    return {
        "arena_id": row["id"],
        "timezone": row.get("timezone") or "Europe/Minsk",
        "from": start.isoformat(),
        "to": end.isoformat(),
        "days": days,
        "ohm_days": ohm_days,
        "figure_days": figure_days,
        "family_days": family_days,
        "kinds": list(CLIENT_ICE_SESSION_KINDS),
        # TASK-146: насколько свежо это расписание (schedule_stale и др.).
        "freshness": _schedule_freshness(row),
    }


# Сколько ближайших окон тренера отдаём на карточке катка и на сколько дней вперёд смотрим.
TRAINER_WINDOWS_LIMIT = 6
TRAINER_WINDOWS_DAYS = 7
# Запас строк на тренера: часть отсеет правило «не раньше чем за N рабочих часов».
_TRAINER_WINDOWS_FETCH = 40


async def _trainer_windows_on_arena(
    session: AsyncSession,
    arena_id: int | None,
    trainer_ids: list[int],
    *,
    timezone_name: str,
    now: datetime | None = None,
    limit: int = TRAINER_WINDOWS_LIMIT,
    days: int = TRAINER_WINDOWS_DAYS,
) -> dict[int, list[dict[str, Any]]]:
    """Ближайшие свободные окна тренеров именно на этой арене — один запрос на всех.

    ``limit`` — окон на тренера; страница тренера берёт всю неделю (``site_trainer_page.WEEK_WINDOWS_LIMIT``).
    ``days`` — как далеко вперёд смотреть; страница тренера берёт запас, потому что её неделя
    начинается с первого дня с окнами, а не с сегодня.

    ``arena_id=None`` — на всех площадках тренера (страница тренера ``/t/…``); у окна тогда
    есть ``arena_id``, чтобы подписать, где оно.

    Критерии «свободно и доступно для записи» те же, что в ``/client/slots`` без
    ``service_id``: слот ``available`` на одного (capacity = 1), без активной брони,
    не раньше чем за ``min_hours_before_booking`` рабочих часов, группа не в архиве.
    Арена — ``COALESCE(slots.arena_id, trainers.primary_arena_id)``, как у
    ``free_slots_14d`` на карточке: слот без арены относится к основной арене тренера.

    Время слота в базе — стенное по Минску (``NOTIFICATION_TZ``), как во всей записи;
    момент считаем оттуда, а ``starts_at``/``time``/``day`` отдаём в поясе арены.
    """
    if not trainer_ids:
        return {}
    moment = now if now is not None else datetime.now(timezone.utc)
    slot_tz = ZoneInfo(NOTIFICATION_TZ)
    view_tz = ZoneInfo(timezone_name)
    now_slot = moment.astimezone(slot_tz)
    horizon = moment + timedelta(days=days)
    result = await session.execute(
        text(
            """
            SELECT q.id, q.trainer_id, q.slot_date, q.start_time, q.end_time, q.min_hours, q.arena_id
            FROM (
                SELECT s.id, s.trainer_id, s.slot_date, s.start_time, s.end_time,
                       COALESCE(s.arena_id, t.primary_arena_id) AS arena_id,
                       COALESCE(tp.min_hours_before_booking, 3) AS min_hours,
                       ROW_NUMBER() OVER (
                           PARTITION BY s.trainer_id ORDER BY s.slot_date, s.start_time, s.id
                       ) AS rn
                FROM slots s
                JOIN trainers t ON t.id = s.trainer_id
                LEFT JOIN trainer_profiles tp ON tp.trainer_id = s.trainer_id
                LEFT JOIN training_groups tg ON tg.id = s.training_group_id
                WHERE s.trainer_id = ANY(:tids)
                  AND (CAST(:aid AS integer) IS NULL OR COALESCE(s.arena_id, t.primary_arena_id) = :aid)
                  AND s.status = 'available'
                  AND COALESCE(s.capacity, 1) = 1
                  AND s.slot_date >= :d_from AND s.slot_date <= :d_to
                  AND ((s.slot_date + s.start_time) AT TIME ZONE :slot_tz) > :now
                  AND ((s.slot_date + s.start_time) AT TIME ZONE :slot_tz) <= :horizon
                  AND (s.training_group_id IS NULL OR (tg.id IS NOT NULL AND tg.status != 'archived'))
                  AND NOT EXISTS (
                      SELECT 1 FROM bookings b
                      WHERE b.slot_id = s.id AND b.status IN ('pending', 'confirmed')
                  )
            ) q
            WHERE q.rn <= :fetch
            ORDER BY q.trainer_id, q.slot_date, q.start_time, q.id
            """
        ),
        {
            "tids": trainer_ids,
            "aid": arena_id,
            "slot_tz": NOTIFICATION_TZ,
            "now": moment,
            "horizon": horizon,
            "d_from": now_slot.date(),
            "d_to": horizon.astimezone(slot_tz).date(),
            "fetch": max(_TRAINER_WINDOWS_FETCH, int(limit)),
        },
    )
    today = moment.astimezone(view_tz).date()
    out: dict[int, list[dict[str, Any]]] = {}
    for slot_id, trainer_id, slot_date, start_time, end_time, min_hours, slot_arena_id in result.fetchall():
        bucket = out.setdefault(int(trainer_id), [])
        if len(bucket) >= limit:
            continue
        if working_hours_between(now_slot, slot_date, start_time) < int(min_hours):
            continue
        starts = datetime.combine(slot_date, start_time, tzinfo=slot_tz).astimezone(view_tz)
        ends: datetime | None = None
        if end_time:
            ends = datetime.combine(slot_date, end_time, tzinfo=slot_tz).astimezone(view_tz)
            if ends <= starts:
                ends = None
        day = short_day_word(starts.date(), today=today)
        if (starts.date() - today).days >= TRAINER_WINDOWS_DAYS:
            day = f"{day}, {starts.day:02d}.{starts.month:02d}"
        bucket.append(
            {
                "slot_id": int(slot_id),
                "arena_id": int(slot_arena_id) if slot_arena_id is not None else None,
                "starts_at": starts.isoformat(),
                "ends_at": ends.isoformat() if ends else None,
                "time": format_clock(starts.strftime("%H:%M")),
                "day": day,
                # Окно ведёт в карточку тренера (владелец 2026-10-20): там весь контекст и запись.
                # Прежний book?slot_id=… без trainer_id зависал на «Готовим форму записи».
                "href": f"catalog?trainer_id={int(trainer_id)}",
            }
        )
    return {tid: wins for tid, wins in out.items() if wins}


async def list_public_arena_trainers(
    session: AsyncSession, arena_ref: str, *, city_id: int | None = None
) -> dict[str, Any] | None:
    row = await _load_arena_by_ref(session, arena_ref, city_id=city_id)
    if row is None:
        return None
    items, total = await list_active_trainers_for_client(
        session, limit=50, offset=0, arena_id=int(row["id"])
    )
    trainer_ids = [int(t["id"]) for t in items]
    open_grp = await batch_open_groups_count_for_trainers(session, trainer_ids)
    out = []
    for trainer in items:
        body = sanitize_trainer_for_public_catalog(trainer)
        availability = await get_trainer_booking_availability(session, int(body["id"]))
        body["can_book"] = availability["can_book"]
        body["open_groups_count"] = int(open_grp.get(body["id"], 0))
        out.append(body)
    # Окна — одним запросом на всех тренеров арены; без записи окон нет.
    windows = await _trainer_windows_on_arena(
        session,
        int(row["id"]),
        [int(t["id"]) for t in out if t["can_book"]],
        timezone_name=str(row.get("timezone") or NOTIFICATION_TZ),
    )
    for body in out:
        body["windows"] = windows.get(int(body["id"]), [])
    # «от N за занятие» — та же цифра, что на сайте (тарифы, групповые, абонементы).
    from src.application.trainer_min_price import enrich_min_session_price

    await enrich_min_session_price(session, out)
    groups, _groups_total = await list_open_training_groups_catalog(
        session, arena_id=int(row["id"]), limit=50, offset=0
    )
    return {
        "arena_id": row["id"],
        "items": out,
        "total": total,
        "groups": groups,
    }


def _search_amenities(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip().startswith("{"):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _search_groups(
    places: list[dict[str, Any]],
    people: list[dict[str, Any]],
    cities: list[dict[str, Any]],
    *,
    city_id: int | None,
    city_name: str,
    limit: int,
) -> list[dict[str, Any]]:
    """Places in the open city stay in their own group when other cities also hit."""
    local = [row for row in places if city_id is not None and row.get("city_id") == city_id]
    other = [row for row in places if row.get("city_id") != city_id]
    if local and other:
        arena_groups = [
            {"type": "arena", "label": city_name or "Этот город", "items": local[:limit]},
            {"type": "arena", "label": "Другие города", "items": other[:4]},
        ]
    else:
        arena_groups = [{"type": "arena", "label": "Места", "items": (local or other)[:limit]}]
    return [
        *arena_groups,
        {"type": "trainer", "label": "Тренеры", "items": people[:limit]},
        {"type": "city", "label": "Города", "items": cities[:limit]},
    ]


async def search_public_ice(
    session: AsyncSession,
    q: str,
    *,
    limit: int = SEARCH_LIMIT,
    city_id: int | None = None,
) -> dict[str, Any]:
    """Name, street, service word, venue word, and a light typo — ranked for one city."""
    query = (q or "").strip()
    if len(query) < 2:
        raise IcePublicQueryError("q must be at least 2 characters")
    cap = max(1, min(int(limit or SEARCH_LIMIT), 20))
    scoped = int(city_id) if city_id is not None else None
    arenas = await session.execute(
        text(
            f"""
            SELECT a.id, p.slug, a.name, a.address, a.city_id, p.district, c.name AS city_name,
                   a.venue_type, p.amenities,
                   LEFT(coalesce(p.short_description, ''), 400) AS blurb
            FROM arenas a
            LEFT JOIN arena_profiles p ON p.arena_id = a.id
            JOIN cities c ON c.id = a.city_id
            WHERE {PUBLIC_ARENA_VISIBLE_SQL}
            """
        ),
        public_scope_params(),
    )
    place_rows = []
    for raw in arenas.mappings():
        place_rows.append(
            {
                "id": int(raw["id"]),
                "slug": raw["slug"],
                "name": raw["name"],
                "address": scrub_dossier_leaks_from_public_text(raw["address"]) or "",
                "city_id": int(raw["city_id"]),
                "district": sanitize_public_district(raw["district"]) or "",
                "city_name": raw["city_name"] or "",
                "venue_type": normalize_venue_type(raw["venue_type"]),
                "amenities": _search_amenities(raw["amenities"]),
                "blurb": scrub_dossier_leaks_from_public_text(raw["blurb"]) or "",
                # Поиск по бренду («bauer», «edea») находит магазины, где эта фирма бывает.
                "brands": (
                    brands_for_shop(raw["city_name"], raw["name"])
                    if normalize_venue_type(raw["venue_type"]) == VENUE_TYPE_SHOP
                    else []
                ),
            }
        )
    ohm_ids: set[int] = set()
    if query_wants_ohm(query):
        ohm = await session.execute(
            text(
                f"""
                SELECT DISTINCT s.arena_id
                FROM ice_sessions s
                WHERE {_OHM_SESSION_SQL}
                """
            ),
            {"st": STATUS_ACTIVE, "now": datetime.now(timezone.utc)},
        )
        ohm_ids = {int(row[0]) for row in ohm.fetchall()}
    trainers = await session.execute(
        text(
            f"""
            SELECT t.id, p.first_name, p.last_name, p.city_id, c.name AS city_name
            FROM trainers t
            JOIN trainer_profiles p ON p.trainer_id = t.id
            LEFT JOIN cities c ON c.id = p.city_id
            WHERE {CATALOG_LISTED_SQL}
            """
        )
    )
    people_rows = [dict(row) for row in trainers.mappings()]
    city_result = await session.execute(
        text(
            f"""
            SELECT id, name
            FROM cities
            WHERE {public_city_scope_sql("cities")}
            """
        ),
        public_scope_params(),
    )
    city_rows = [dict(row) for row in city_result.mappings()]
    city_name = ""
    if scoped is not None:
        for row in city_rows:
            if int(row["id"]) == scoped:
                city_name = str(row["name"] or "")
                break
    places = [
        {
            "id": hit["id"],
            "slug": hit["slug"],
            "name": hit["name"],
            "city_id": hit["city_id"],
            "district": hit["district"],
            "city_name": hit["city_name"],
            "venue_type": hit["venue_type"],
            "venue_chip": venue_type_chip(hit["venue_type"]),
            "address": hit["address"],
            "hint": hit["hint"],
        }
        for hit in rank_places(query, place_rows, city_id=scoped, ohm_ids=ohm_ids)
    ]
    people = [
        {
            "id": hit["id"],
            "first_name": hit["first_name"],
            "last_name": hit["last_name"],
            "name": hit["name"],
            "city_id": hit["city_id"],
            "city_name": hit["city_name"],
            "hint": hit["hint"],
        }
        for hit in rank_people(query, people_rows, city_id=scoped)
    ]
    found_cities = [
        {"id": hit["id"], "name": hit["name"]} for hit in rank_cities(query, city_rows)
    ]
    return {
        "q": query,
        "groups": _search_groups(
            places, people, found_cities, city_id=scoped, city_name=city_name, limit=cap
        ),
    }


_ICE_CITIES_SQL = f"""
SELECT
  c.id,
  c.name,
  c.sort_order,
  c.country,
  COUNT(DISTINCT rink.id)::int AS map_rink_count,
  COUNT(DISTINCT coach.trainer_id)::int AS trainer_count,
  AVG(rink.latitude) AS latitude,
  AVG(rink.longitude) AS longitude
FROM cities c
LEFT JOIN (
  SELECT a.city_id, a.id, a.latitude, a.longitude
  FROM arenas a
  LEFT JOIN arena_profiles p ON p.arena_id = a.id
  JOIN cities c ON c.id = a.city_id
  WHERE {PUBLIC_ARENA_VISIBLE_SQL}
    AND a.latitude IS NOT NULL AND a.longitude IS NOT NULL
) rink ON rink.city_id = c.id
LEFT JOIN (
  SELECT tc.city_id, tc.trainer_id
  FROM trainer_cities tc
  JOIN trainers t ON t.id = tc.trainer_id
    AND {CATALOG_LISTED_SQL}
  UNION
  SELECT p.city_id, p.trainer_id
  FROM trainer_profiles p
  JOIN trainers t ON t.id = p.trainer_id
    AND {CATALOG_LISTED_SQL}
  WHERE p.city_id IS NOT NULL
) coach ON coach.city_id = c.id
WHERE {PUBLIC_CITY_SCOPE_SQL}
GROUP BY c.id, c.name, c.sort_order, c.country
HAVING COUNT(DISTINCT rink.id) > 0 OR COUNT(DISTINCT coach.trainer_id) > 0
ORDER BY c.sort_order, c.id
"""


async def list_ice_cities(session: AsyncSession) -> dict[str, Any]:
    """Cities that belong on the Ice tab picker: a map rink and/or a catalog trainer."""
    result = await session.execute(
        text(_ICE_CITIES_SQL), public_scope_params()
    )
    items: list[dict[str, Any]] = []
    for row in result.mappings():
        lat = row["latitude"]
        lon = row["longitude"]
        items.append(
            {
                "id": int(row["id"]),
                "name": row["name"],
                "sort_order": int(row["sort_order"] or 0),
                "country": row["country"],
                "map_rink_count": int(row["map_rink_count"] or 0),
                "trainer_count": int(row["trainer_count"] or 0),
                "latitude": float(lat) if lat is not None else None,
                "longitude": float(lon) if lon is not None else None,
            }
        )
    return {"items": items}


async def record_ice_city_interest(
    session: AsyncSession,
    *,
    city_id: int,
    intent: str | None = None,
    source: str | None = None,
    telegram_id: int | None = None,
) -> dict[str, Any] | None:
    """Persist a client tap that they want skating in a city without map rinks.

    ``telegram_id`` is the client catalog key: a repeat tap by the same person in the same
    city is one row. ``identified`` tells the client whether there is anybody to notify later.
    """
    found = await session.execute(
        text("SELECT 1 FROM cities WHERE id = :id AND is_active"),
        {"id": int(city_id)},
    )
    if found.first() is None:
        return None
    intent_value = parse_intent(intent) if intent else INTENT_SKATE
    src = str(source or "coming_soon_cta").strip()[:32] or "coming_soon_cta"
    params = {"city_id": int(city_id), "intent": intent_value, "source": src, "tg": telegram_id}
    if telegram_id is None:
        inserted = await session.execute(
            text(
                """
                INSERT INTO ice_city_interest (city_id, intent, source)
                VALUES (:city_id, :intent, :source)
                RETURNING id
                """
            ),
            params,
        )
        row_id = int(inserted.scalar_one())
    else:
        await session.execute(
            text(
                """
                INSERT INTO ice_city_interest (city_id, intent, source, telegram_id)
                VALUES (:city_id, :intent, :source, :tg)
                ON CONFLICT (city_id, intent, telegram_id) WHERE telegram_id IS NOT NULL
                DO NOTHING
                """
            ),
            params,
        )
        row_id = int(
            (
                await session.execute(
                    text(
                        """
                        SELECT id FROM ice_city_interest
                        WHERE city_id = :city_id AND intent = :intent AND telegram_id = :tg
                        """
                    ),
                    params,
                )
            ).scalar_one()
        )
    await session.commit()
    return {"ok": True, "id": row_id, "identified": telegram_id is not None}

