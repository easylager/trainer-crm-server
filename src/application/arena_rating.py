"""Оценка катка после визита: среднее с первой оценки, слова — если человек написал."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from src.shared.notification_hours import NOTIFICATION_TZ
from src.shared.phone_guard import is_valid_public_phone

logger = logging.getLogger(__name__)

MINSK = ZoneInfo(NOTIFICATION_TZ)
NOTE_LIMIT = 400
NOTES_SHOWN = 8


def ru_count(n: int, one: str, few: str, many: str) -> str:
    n = abs(int(n))
    tail = n % 100
    if 11 <= tail <= 14:
        word = many
    else:
        last = tail % 10
        word = one if last == 1 else few if 2 <= last <= 4 else many
    return f"{n} {word}"


def score_label(avg: Decimal) -> str:
    rounded = avg.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    return f"{rounded:.1f}".replace(".", ",")


_URL_MARKERS = re.compile(
    r"(?i)(?:https?://|www\.|t\.me/|telegram\.me/|vk\.com/|viber://|wa\.me/)"
)
_MENTION = re.compile(r"(?<![\w@])@[a-zA-Z0-9_]{3,}")
_BARE_DOMAIN = re.compile(
    r"(?i)(?<![@\w/])(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"(?:ru|by|com|org|net|io|me|info|biz)(?:/[^\s]*)?"
)
_CYR_WORD_EDGE = r"(?<![а-яёА-ЯЁa-zA-Z])"
_PROFANITY = re.compile(
    _CYR_WORD_EDGE
    + r"(?:хуй|хуя|хуе|хую|хуём|пизда|пизде|пизду|пиздой|пиздец|блять|блядь|бля|"
    r"ебать|ебан|ебёт|ёбан|ёб|сука|мудила|мудило)"
    + r"(?![а-яёА-ЯЁa-zA-Z])",
    re.IGNORECASE,
)


def clean_note(raw: str) -> str | None:
    text_value = " ".join(str(raw or "").replace("\x00", "").split())
    if not text_value or text_value.startswith("/"):
        return None
    if len(text_value) > NOTE_LIMIT:
        text_value = text_value[:NOTE_LIMIT].rstrip()
    return text_value or None


def public_ice_note_text(raw: str) -> str | None:
    """Текст для карточки катка: без ссылок, телефонов и мата."""
    text_value = clean_note(raw)
    if text_value is None:
        return None
    if (
        _URL_MARKERS.search(text_value)
        or _MENTION.search(text_value)
        or _BARE_DOMAIN.search(text_value)
        or is_valid_public_phone(text_value)
    ):
        return None
    if _PROFANITY.search(text_value):
        return None
    return text_value


def public_name(first_name: str | None) -> str:
    word = str(first_name or "").strip().split(" ", 1)[0][:24]
    return word or "Катающийся"


def when_phrase(moment: datetime, *, now: datetime) -> str:
    seen = moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
    current = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    delta = (current.astimezone(MINSK).date() - seen.astimezone(MINSK).date()).days
    if delta <= 0:
        return "сегодня"
    if delta == 1:
        return "вчера"
    return ru_count(delta, "день", "дня", "дней") + " назад"


def _score(value: Any) -> int | None:
    try:
        score = int(value)
    except (TypeError, ValueError):
        return None
    return score if 1 <= score <= 5 else None


def ratings_view(rows: Sequence[Mapping[str, Any]], *, now: datetime) -> dict[str, Any] | None:
    """Сводка для карточки. Пусто — None, чтобы страница без оценок не менялась."""
    scores = [score for row in rows if (score := _score(row.get("ice_score"))) is not None]
    if not scores:
        return None
    buckets = {n: 0 for n in range(1, 6)}
    for score in scores:
        buckets[score] += 1
    peak = max(buckets.values()) or 1
    bars = [
        {"score": n, "n": buckets[n], "width": int(round(100 * buckets[n] / peak))}
        for n in range(5, 0, -1)
    ]
    notes: list[dict[str, Any]] = []
    for row in rows:
        body = clean_note(str(row.get("ice_note") or ""))
        score_n = _score(row.get("ice_score"))
        if not body or score_n is None:
            continue
        answered = row.get("answered_at")
        notes.append(
            {
                "name": public_name(row.get("first_name")),
                "score": score_n,
                "stars": "★" * score_n,
                "text": body,
                "when": when_phrase(answered, now=now) if isinstance(answered, datetime) else "",
            }
        )
        if len(notes) >= NOTES_SHOWN:
            break
    avg = Decimal(sum(scores)) / Decimal(len(scores))
    return {
        "score": score_label(avg),
        "count": len(scores),
        "count_label": ru_count(len(scores), "оценка", "оценки", "оценок"),
        "bars": bars,
        "notes": notes,
    }


async def rating_column_ready(session: AsyncSession) -> bool:
    """Пока миграция не накатилась, карточка и бот живут как раньше.

    Не кэшируем: колонка может появиться в этой сессии и исчезнуть с откатом теста.
    """
    found = await session.scalar(
        text(
            """
            SELECT 1
            FROM information_schema.columns
            WHERE table_schema = 'public'
              AND table_name = 'ice_going_asks'
              AND column_name = 'ice_score'
            """
        )
    )
    return bool(found)


async def going_ask_arena_column_ready(session: AsyncSession) -> bool:
    found = await session.scalar(
        text(
            """
            SELECT 1
            FROM information_schema.columns
            WHERE table_schema = 'public'
              AND table_name = 'ice_going_asks'
              AND column_name = 'arena_id'
            """
        )
    )
    return bool(found)


_RATING_BY_ARENA_SQL = """
    SELECT k.ice_score, k.ice_note, k.answered_at, c.first_name
    FROM ice_going_asks k
    JOIN clients c ON c.id = k.client_id
    WHERE k.arena_id = :aid
      AND k.went IS TRUE
      AND k.ice_score BETWEEN 1 AND 5
      AND COALESCE(c.is_sandbox, false) = false
    ORDER BY k.answered_at DESC NULLS LAST, k.id DESC
"""

_rating_by_arena_ok: bool | None = None


def invalidate_public_ice_rating_cache() -> None:
    global _rating_by_arena_ok
    _rating_by_arena_ok = None


def _missing_ice_going_arena_id_column(exc: BaseException) -> bool:
    parts = [str(exc)]
    if isinstance(exc, DBAPIError) and exc.orig is not None:
        parts.append(str(exc.orig))
    msg = " ".join(parts).lower()
    return "ice_going_asks" in msg and "arena_id" in msg and (
        "does not exist" in msg or "undefinedcolumn" in msg
    )


_RATING_BY_SESSION_SQL = """
    SELECT k.ice_score, k.ice_note, k.answered_at, c.first_name
    FROM ice_going_asks k
    JOIN ice_sessions s ON s.id = k.ice_session_id
    JOIN clients c ON c.id = k.client_id
    WHERE s.arena_id = :aid
      AND k.went IS TRUE
      AND k.ice_score BETWEEN 1 AND 5
      AND COALESCE(c.is_sandbox, false) = false
    ORDER BY k.answered_at DESC NULLS LAST, k.id DESC
"""


async def _fetch_ice_ratings(session: AsyncSession, params: dict[str, int]) -> list[Any] | None:
    global _rating_by_arena_ok
    if _rating_by_arena_ok is False:
        return (await session.execute(text(_RATING_BY_SESSION_SQL), params)).mappings().all()
    if _rating_by_arena_ok is True:
        return (await session.execute(text(_RATING_BY_ARENA_SQL), params)).mappings().all()
    try:
        rows = (await session.execute(text(_RATING_BY_ARENA_SQL), params)).mappings().all()
        _rating_by_arena_ok = True
        return rows
    except Exception as exc:
        if not _missing_ice_going_arena_id_column(exc):
            logger.exception("ice rating read failed arena_id=%s", params.get("aid"))
            try:
                await session.rollback()
            except Exception:
                logger.exception("ice rating rollback failed arena_id=%s", params.get("aid"))
            return None
        try:
            await session.rollback()
        except Exception:
            logger.exception("ice rating rollback failed arena_id=%s", params.get("aid"))
            return None
        try:
            rows = (await session.execute(text(_RATING_BY_SESSION_SQL), params)).mappings().all()
            _rating_by_arena_ok = False
            return rows
        except Exception:
            logger.exception("ice rating read failed arena_id=%s", params.get("aid"))
            try:
                await session.rollback()
            except Exception:
                logger.exception("ice rating rollback failed arena_id=%s", params.get("aid"))
            return None


async def public_ice_rating(session: AsyncSession, arena_id: int, *, now: datetime | None = None) -> dict[str, Any] | None:
    """Оценки этого катка. Без information_schema: denorm arena_id после 0339, иначе join по сеансу."""
    rows = await _fetch_ice_ratings(session, {"aid": int(arena_id)})
    if rows is None:
        return None
    return ratings_view(rows, now=now or datetime.now(timezone.utc))
