"""Типичная загрузка сеанса по правилам дня и часа (TASK-290)."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime, time as dt_time, timedelta, timezone
from typing import Any, Iterable, Mapping, Sequence

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

LoadLevel = str  # calm | medium | busy

LEVEL_CALM: LoadLevel = "calm"
LEVEL_MEDIUM: LoadLevel = "medium"
LEVEL_BUSY: LoadLevel = "busy"
LOAD_LEVELS: tuple[LoadLevel, ...] = (LEVEL_CALM, LEVEL_MEDIUM, LEVEL_BUSY)

LOAD_LABELS: dict[LoadLevel, str] = {
    LEVEL_CALM: "Свободно",
    LEVEL_MEDIUM: "Средне",
    LEVEL_BUSY: "Людно",
}

# Слово уровня живёт в «Выбранном сеансе» и в доступном имени; на квадрате — только черточки.
LOAD_PLAN_LINES: dict[LoadLevel, str] = {
    LEVEL_CALM: "Обычно свободно — можно без спешки",
    LEVEL_MEDIUM: "Обычно народу в меру",
    LEVEL_BUSY: "Обычно людно — билет лучше взять заранее",
}

# После «Я иду»: те же черточки, но текст без «обычно».
OBSERVED_PLAN_LINES: dict[LoadLevel, str] = {
    LEVEL_CALM: "Сказали: свободно",
    LEVEL_MEDIUM: "Сказали: народу в меру",
    LEVEL_BUSY: "Сказали: людно",
}
OBSERVED_WORDS: dict[LoadLevel, str] = {
    LEVEL_CALM: "сказали свободно",
    LEVEL_MEDIUM: "сказали в меру",
    LEVEL_BUSY: "сказали людно",
}
RULE_WORDS: dict[LoadLevel, str] = {
    LEVEL_CALM: "обычно свободно",
    LEVEL_MEDIUM: "обычно в меру",
    LEVEL_BUSY: "обычно людно",
}

_VOTE_TO_LEVEL: dict[int, LoadLevel] = {1: LEVEL_CALM, 2: LEVEL_MEDIUM, 3: LEVEL_BUSY}
_LEVEL_RANK: dict[LoadLevel, int] = {LEVEL_CALM: 0, LEVEL_MEDIUM: 1, LEVEL_BUSY: 2}


LOW_SEATS = 30
SEAT_CHECK_MAX_AGE = timedelta(minutes=20)
VAGUE_WINDOW = timedelta(minutes=60)
VAGUE_SEAT_LABEL = "мало мест, проверь в кассе"
CLOSED_SEAT_LABEL = "продажа закрыта"
_FUTURE_SKEW = timedelta(minutes=2)
_LIVE_SEATS_RE = re.compile(r"^(\d+)\s+мест[а-я]*$", re.IGNORECASE)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def is_cash_seat_note(note: object) -> bool:
    """Заметка кассы, а не «30–35 человек» у ОХМ."""
    text = str(note or "").strip().lower()
    if text in {"нет мест", CLOSED_SEAT_LABEL, VAGUE_SEAT_LABEL}:
        return True
    return _LIVE_SEATS_RE.match(text) is not None


def seat_check_is_fresh(
    checked_at: datetime | None,
    now: datetime,
    *,
    max_age: timedelta = SEAT_CHECK_MAX_AGE,
) -> bool:
    """Проверка кассы не старше max_age. Далеко в будущем — не свежая."""
    if not isinstance(checked_at, datetime):
        return False
    skew = _as_utc(checked_at) - _as_utc(now)
    if skew > _FUTURE_SKEW:
        return False
    return _as_utc(now) - _as_utc(checked_at) <= max_age


def starts_within(starts_at: datetime | None, now: datetime, *, window: timedelta) -> bool:
    if not isinstance(starts_at, datetime):
        return False
    delta = _as_utc(starts_at) - _as_utc(now)
    return timedelta(0) < delta < window


def live_seats(note: object) -> tuple[int, str] | None:
    """Живой остаток кассы из ``capacity_note`` («70 мест» / «нет мест») → (число, «23 места»).

    Где он есть, квадрат сеанса показывает его вместо шкалы «обычно». Иные заметки
    (у ОХМ «30–35 человек») остатком не считаются.
    """
    from src.application.ice_city_day import plural_ru

    text = str(note or "").strip()
    low = text.lower()
    if low == "нет мест":
        return 0, "нет мест"
    if low == CLOSED_SEAT_LABEL:
        return 0, CLOSED_SEAT_LABEL
    match = _LIVE_SEATS_RE.match(text)
    if not match:
        return None
    n = int(match.group(1))
    return n, f"{n} {plural_ru(n, 'место', 'места', 'мест')}"


def shown_capacity_note(
    note: object,
    *,
    checked_at: datetime | None,
    starts_at: datetime | None,
    now: datetime,
) -> str | None:
    """Что можно показать человеку. Старую цифру кассы не показываем.

    Чужие заметки возвращаем как есть. За час до сеанса и при 30 местах и меньше
    точное число прячем: за это время касса часто уходит в ноль между опросами.
    """
    raw = str(note).strip() if note is not None else ""
    if not raw:
        return None
    if not is_cash_seat_note(raw):
        return raw
    if not seat_check_is_fresh(checked_at, now):
        return None
    seats = live_seats(raw)
    if (
        seats is not None
        and 0 < seats[0] <= LOW_SEATS
        and starts_within(starts_at, now, window=VAGUE_WINDOW)
    ):
        return VAGUE_SEAT_LABEL
    return raw


def public_seat_label(
    note: object,
    *,
    checked_at: datetime | None,
    starts_at: datetime | None,
    now: datetime,
) -> str | None:
    """Короткая фраза для ленты, тизера и «Лёд рядом». Нет свежей кассы — None."""
    shown = shown_capacity_note(note, checked_at=checked_at, starts_at=starts_at, now=now)
    if not is_cash_seat_note(shown):
        return None
    if str(shown).strip().lower() == VAGUE_SEAT_LABEL:
        return VAGUE_SEAT_LABEL
    seats = live_seats(shown)
    if seats is None:
        return None
    return seats[1]


def live_seats_plan_line(note: object) -> str:
    text = str(note or "").strip().lower()
    if text == VAGUE_SEAT_LABEL:
        return "Мало мест, проверь в кассе"
    if text == CLOSED_SEAT_LABEL:
        return "Продажа закрыта"
    seats = live_seats(note)
    if seats is None:
        return ""
    n, label = seats
    if n == 0:
        return "Мест не осталось"
    return f"Осталось {label}" + (", лучше взять сейчас" if n <= LOW_SEATS else "")


def live_seats_html(note: object) -> str:
    text = str(note or "").strip()
    if text.lower() == VAGUE_SEAT_LABEL:
        return f'<span class="b-seats b-seats--low">{VAGUE_SEAT_LABEL}</span>'
    seats = live_seats(note)
    if seats is None:
        return ""
    n, label = seats
    low = " b-seats--low" if n <= LOW_SEATS else ""
    return f'<span class="b-seats{low}">{label}</span>'


def load_meter_html(level: object) -> str:
    """Три черточки шкалы. Неизвестный уровень — пустая строка, без заглушки."""
    if not isinstance(level, str) or level not in LOAD_PLAN_LINES:
        return ""
    return (
        f'<span class="b-load" data-level="{level}" role="img" aria-label="{LOAD_PLAN_LINES[level]}">'
        "<i></i><i></i><i></i></span>"
    )


TYPICAL_LOAD_SESSION_KINDS = frozenset({"public_skate", "open_ice", "hockey_practice"})

DAY_MON_THU = "mon_thu"
DAY_FRI = "fri"
DAY_SAT = "sat"
DAY_SUN = "sun"

_SCOPE_ALL = "all"
_SCOPE_CHARACTER = "character"
_SCOPE_ARENA = "arena"

_CACHE_TTL_SEC = 60.0
_cache_mono: float | None = None
_cache_ctx: SessionLoadContext | None = None
_observed_votes_by_arena_ok: bool | None = None
_observed_votes_by_arena_ok: bool | None = None


@dataclass(frozen=True)
class LoadRule:
    id: int
    scope: str
    character: str | None
    arena_id: int | None
    day_group: str
    starts_from: dt_time
    starts_before: dt_time | None
    level: LoadLevel
    source: str

    @property
    def specificity(self) -> int:
        if self.scope == _SCOPE_ARENA:
            return 3
        if self.scope == _SCOPE_CHARACTER:
            return 2
        return 1

    def interval_minutes(self) -> int:
        end = self.starts_before or dt_time(23, 59, 59)
        start_m = self.starts_from.hour * 60 + self.starts_from.minute
        end_m = end.hour * 60 + end.minute
        if end_m <= start_m and self.starts_before is None:
            return 24 * 60 - start_m
        width = end_m - start_m
        return max(width, 1)


@dataclass(frozen=True)
class SessionLoadContext:
    rules: tuple[LoadRule, ...]
    character_by_arena: dict[int, str]
    # (arena_id, python weekday 0=пн, «HH:MM») → голоса 1/2/3 тех, кто катался.
    observed_votes: dict[tuple[int, int, str], tuple[int, ...]] = field(default_factory=dict)


def invalidate_session_load_cache() -> None:
    from src.application.arena_rating import invalidate_public_ice_rating_cache

    global _cache_mono, _cache_ctx, _observed_votes_by_arena_ok
    _cache_mono = None
    _cache_ctx = None
    _observed_votes_by_arena_ok = None
    invalidate_public_ice_rating_cache()


def weekday_to_day_group(weekday: int) -> str:
    if weekday <= 3:
        return DAY_MON_THU
    if weekday == 4:
        return DAY_FRI
    if weekday == 5:
        return DAY_SAT
    return DAY_SUN


def _parse_local_time(value: Any) -> dt_time:
    if isinstance(value, dt_time):
        return value.replace(tzinfo=None)
    if isinstance(value, datetime):
        return value.time().replace(tzinfo=None)
    text_val = str(value or "").strip()
    if not text_val:
        return dt_time(0, 0)
    parts = text_val.split(":")
    hour = int(parts[0])
    minute = int(parts[1]) if len(parts) > 1 else 0
    return dt_time(hour, minute)


def _time_in_interval(starts_at_local: dt_time, starts_from: dt_time, starts_before: dt_time | None) -> bool:
    if starts_at_local < starts_from:
        return False
    if starts_before is None:
        return True
    return starts_at_local < starts_before


def _shift_level(level: LoadLevel, character: str) -> LoadLevel:
    if character == "quiet":
        if level == LEVEL_BUSY:
            return LEVEL_MEDIUM
        if level == LEVEL_MEDIUM:
            return LEVEL_CALM
        return LEVEL_CALM
    if character == "hot":
        if level == LEVEL_CALM:
            return LEVEL_MEDIUM
        if level == LEVEL_MEDIUM:
            return LEVEL_BUSY
        return LEVEL_BUSY
    return level


def resolve_level(
    rules: Sequence[LoadRule],
    *,
    arena_id: int,
    character: str,
    local_weekday: int,
    starts_at_local: dt_time | str,
) -> LoadLevel:
    """Самое конкретное правило + сдвиг характера, если победило не правило арены."""
    start = _parse_local_time(starts_at_local)
    day_group = weekday_to_day_group(int(local_weekday))
    matching: list[LoadRule] = []
    for rule in rules:
        if rule.day_group != day_group:
            continue
        if not _time_in_interval(start, rule.starts_from, rule.starts_before):
            continue
        if rule.scope == _SCOPE_ARENA and rule.arena_id != int(arena_id):
            continue
        if rule.scope == _SCOPE_CHARACTER and rule.character != character:
            continue
        matching.append(rule)

    if not matching:
        return LEVEL_MEDIUM

    def sort_key(r: LoadRule) -> tuple[int, int]:
        return (r.specificity, -r.interval_minutes())

    winner = max(matching, key=sort_key)
    level = winner.level
    if winner.scope == _SCOPE_ARENA and winner.arena_id == int(arena_id):
        return level
    return _shift_level(level, character)


def _step_toward(prior: LoadLevel, target: LoadLevel) -> LoadLevel:
    a = _LEVEL_RANK[prior]
    b = _LEVEL_RANK[target]
    if a == b:
        return prior
    return LOAD_LEVELS[a + (1 if b > a else -1)]


def blend_observed_load(prior: LoadLevel, votes: Sequence[int]) -> LoadLevel:
    """Один голос сдвигает полоску на шаг; два и больше — медиана отзывов.

    Не ждём три голоса на каждый слот: при шести «я иду» на всю страну это никогда
    не заполнится. Один «яблоку негде» на «обычно свободно» даёт средне, не людно.
    """
    mapped = [_VOTE_TO_LEVEL[v] for v in votes if v in _VOTE_TO_LEVEL]
    if not mapped:
        return prior
    if len(mapped) == 1:
        return _step_toward(prior, mapped[0])
    ranks = sorted(_LEVEL_RANK[level] for level in mapped)
    n = len(ranks)
    if n % 2:
        mid = ranks[n // 2]
    else:
        mid = (ranks[n // 2 - 1] + ranks[n // 2]) / 2
    return LOAD_LEVELS[int(mid + 0.5)] if isinstance(mid, float) else LOAD_LEVELS[mid]


def _clock_key(starts_at_local: dt_time | str) -> str:
    t = _parse_local_time(starts_at_local)
    return f"{t.hour:02d}:{t.minute:02d}"


def _observed_plan_line(level: LoadLevel, n: int) -> str:
    line = OBSERVED_PLAN_LINES[level]
    if n <= 1:
        return line
    from src.shared.ru_text import plural_ru

    return f"{line} · {n} {plural_ru(n, 'голос', 'голоса', 'голосов')}"


def typical_load_fields(
    ctx: SessionLoadContext,
    *,
    arena_id: int,
    kind: str,
    local_date: date | str,
    starts_at_local: dt_time | str,
) -> dict[str, Any] | None:
    if kind not in TYPICAL_LOAD_SESSION_KINDS:
        return None
    # Публичная страница не должна падать из-за шкалы: нет дня или часа — нет уровня.
    if not str(starts_at_local or "").strip():
        return None
    if isinstance(local_date, datetime):
        local_date = local_date.date()
    elif not isinstance(local_date, date):
        try:
            local_date = date.fromisoformat(str(local_date)[:10])
        except ValueError:
            return None
    character = ctx.character_by_arena.get(int(arena_id), "steady")
    weekday = local_date.weekday()
    prior = resolve_level(
        ctx.rules,
        arena_id=int(arena_id),
        character=character,
        local_weekday=weekday,
        starts_at_local=starts_at_local,
    )
    votes = ctx.observed_votes.get((int(arena_id), weekday, _clock_key(starts_at_local)), ())
    level = blend_observed_load(prior, votes)
    people = bool(votes)
    line = _observed_plan_line(level, len(votes)) if people else LOAD_PLAN_LINES[level]
    word = OBSERVED_WORDS[level] if people else RULE_WORDS[level]
    return {
        "typical_load_level": level,
        "typical_load_label": LOAD_LABELS[level],
        "typical_load_line": line,
        "typical_load_word": word,
        "typical_load_source": "people" if people else "rule",
        "typical_load_votes": len(votes),
    }


def attach_typical_load(session: dict[str, Any], ctx: SessionLoadContext) -> None:
    fields = typical_load_fields(
        ctx,
        arena_id=int(session["arena_id"]),
        kind=str(session.get("kind") or ""),
        local_date=session.get("local_date") or "",
        starts_at_local=session.get("starts_at_local") or "",
    )
    if fields:
        session.update(fields)


def attach_typical_load_many(sessions: Iterable[dict[str, Any]], ctx: SessionLoadContext) -> None:
    for item in sessions:
        attach_typical_load(item, ctx)


async def load_session_load_context(session: AsyncSession) -> SessionLoadContext:
    global _cache_mono, _cache_ctx
    now = time.monotonic()
    if _cache_ctx is not None and _cache_mono is not None and now - _cache_mono < _CACHE_TTL_SEC:
        return _cache_ctx

    # Один запрос на правила и нестандартные характеры: страница места не платит лишним
    # обращением к БД (TASK-197), а «steady» — значение по умолчанию и в выборку не входит.
    rows = (
        await session.execute(
            text(
                """
                SELECT 'rule' AS row_kind, id, scope, character, arena_id, day_group,
                       starts_from, starts_before, level, source
                FROM session_load_rules
                UNION ALL
                SELECT 'character', NULL, NULL, load_character, arena_id, NULL,
                       NULL::time, NULL::time, NULL, NULL
                FROM arena_profiles
                WHERE load_character <> 'steady'
                """
            )
        )
    ).fetchall()
    rules = tuple(
        LoadRule(
            id=int(r[1]),
            scope=str(r[2]),
            character=str(r[3]) if r[3] is not None else None,
            arena_id=int(r[4]) if r[4] is not None else None,
            day_group=str(r[5]),
            starts_from=r[6],
            starts_before=r[7],
            level=str(r[8]),
            source=str(r[9]),
        )
        for r in sorted((r for r in rows if r[0] == "rule"), key=lambda r: int(r[1]))
    )
    character_by_arena = {int(r[4]): str(r[3]) for r in rows if r[0] == "character"}
    observed = await _load_observed_votes(session)
    ctx = SessionLoadContext(rules=rules, character_by_arena=character_by_arena, observed_votes=observed)
    _cache_mono = now
    _cache_ctx = ctx
    return ctx


async def _load_observed_votes(session: AsyncSession) -> dict[tuple[int, int, str], tuple[int, ...]]:
    has_table = await session.scalar(text("SELECT to_regclass('public.ice_going_asks')"))
    if not has_table:
        return {}
    load_by_arena_sql = """
        SELECT k.arena_id,
               COALESCE(
                   k.session_weekday,
                   EXTRACT(ISODOW FROM s.local_date)::int - 1
               ) AS weekday,
               COALESCE(
                   k.session_starts_hhmm,
                   to_char(s.starts_at_local, 'HH24:MI')
               ) AS hhmm,
               k.load_level
        FROM ice_going_asks k
        LEFT JOIN ice_sessions s ON s.id = k.ice_session_id
        WHERE k.went IS TRUE
          AND k.load_level IN (1, 2, 3)
          AND k.arena_id IS NOT NULL
          AND k.answered_at >= NOW() - INTERVAL '120 days'
    """
    load_by_session_sql = """
        SELECT s.arena_id,
               EXTRACT(ISODOW FROM s.local_date)::int - 1 AS weekday,
               to_char(s.starts_at_local, 'HH24:MI') AS hhmm,
               k.load_level
        FROM ice_going_asks k
        JOIN ice_sessions s ON s.id = k.ice_session_id
        WHERE k.went IS TRUE
          AND k.load_level IN (1, 2, 3)
          AND k.answered_at >= NOW() - INTERVAL '120 days'
    """
    global _observed_votes_by_arena_ok
    if _observed_votes_by_arena_ok is True:
        rows = (await session.execute(text(load_by_arena_sql))).fetchall()
    else:
        try:
            async with session.begin_nested():
                rows = (await session.execute(text(load_by_arena_sql))).fetchall()
            _observed_votes_by_arena_ok = True
        except Exception as exc:
            from src.application.arena_rating import _missing_ice_going_arena_id_column

            if not _missing_ice_going_arena_id_column(exc):
                return {}
            rows = (await session.execute(text(load_by_session_sql))).fetchall()
    buckets: dict[tuple[int, int, str], list[int]] = {}
    for arena_id, weekday, hhmm, level in rows:
        key = (int(arena_id), int(weekday), str(hhmm))
        buckets.setdefault(key, []).append(int(level))
    return {key: tuple(vals) for key, vals in buckets.items()}


async def enrich_sessions_with_typical_load(
    session: AsyncSession, sessions: Iterable[dict[str, Any]]
) -> None:
    ctx = await load_session_load_context(session)
    attach_typical_load_many(sessions, ctx)


async def enrich_arena_day_payload(session: AsyncSession, days: list[dict[str, Any]]) -> None:
    ctx = await load_session_load_context(session)
    for day in days:
        attach_typical_load_many(day.get("sessions") or [], ctx)
