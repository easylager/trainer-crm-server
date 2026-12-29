"""Мост «Я иду» → «Ледовый маршрут»: напоминание отметиться перед началом сеанса."""

from __future__ import annotations

import html
import logging
from datetime import datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.client_profile_use_cases import sql_client_notify_telegram_id
from src.application.ice_route_catalog import route_venues
from src.application.ice_session_use_cases import CLIENT_ICE_SESSION_KINDS, STATUS_ACTIVE
from src.shared.ice_route_checkin import CHECKIN_BEFORE_START
from src.shared.notification_hours import (
    NOTIFICATION_END_HOUR,
    NOTIFICATION_START_HOUR,
    NOTIFICATION_TZ,
    is_quiet_hours_bypass_active,
)
from src.shared.public_display import format_public_name
from src.shared.ru_text import count_ru

logger = logging.getLogger(__name__)

REMIND_AFTER = timedelta(minutes=15)
BATCH = 20
DEEP_LINK_PARAM = "ice_route"

# Аккаунт «Ледового маршрута»: свой Telegram или аккаунт родителя у семейного профиля.
ACCOUNT_KEY_SQL = sql_client_notify_telegram_id("c")


def route_visit_sql(account: str) -> str:
    """Есть ли у аккаунта визит маршрута на сеанс s.

    Сеанс могли пересоздать при обновлении расписания, поэтому, как и сам маршрут,
    сверяем ещё каток, время начала и вид катания.
    """
    return f"""
        EXISTS (
            SELECT 1 FROM ice_route_visits v
            WHERE v.account_key = {account}
              AND (
                v.ice_session_id = s.id
                OR (v.arena_id = s.arena_id AND v.session_start = s.starts_at_utc AND v.session_kind = s.kind)
              )
        )
    """


async def has_route_visit(session: AsyncSession, *, client_id: int, ice_session_id: int) -> bool:
    found = await session.scalar(
        text(f"""
            SELECT {route_visit_sql(ACCOUNT_KEY_SQL)}
            FROM clients c
            JOIN ice_sessions s ON s.id = :sid
            WHERE c.id = :cid
            """),
        {"cid": int(client_id), "sid": int(ice_session_id)},
    )
    return bool(found)


async def reminder_column_ready(session: AsyncSession) -> bool:
    found = await session.scalar(text("""
            SELECT 1
            FROM information_schema.columns
            WHERE table_schema = 'public'
              AND table_name = 'ice_session_goings'
              AND column_name = 'checkin_reminded_at'
            """))
    return bool(found)


def within_hours(now: datetime) -> bool:
    if is_quiet_hours_bypass_active():
        return True
    local = now.astimezone(ZoneInfo(NOTIFICATION_TZ)).time()
    return time(NOTIFICATION_START_HOUR) <= local < time(NOTIFICATION_END_HOUR)


def checkin_url(base: str, rink_id: int) -> str:
    return f"{base.rstrip('/')}/webapp/client-me?{DEEP_LINK_PARAM}={int(rink_id)}"


def reminder_text(*, place: str, starts_at: datetime, now: datetime) -> str:
    name = html.escape(format_public_name(place) or "каток")
    remaining = (starts_at - now).total_seconds()
    if remaining > 0:
        if remaining < 60:
            head = f"Сеанс на катке «{name}» начнётся меньше чем через минуту."
        else:
            # Цикл работает раз в 30 секунд, поэтому округляем до ближайшей минуты.
            minutes = int(remaining / 60 + 0.5)
            head = f"Через {count_ru(minutes, 'минуту', 'минуты', 'минут')} сеанс на катке «{name}»."
        return f"{head}\n\nКак приедешь, отметь визит в Ледовом маршруте, за визиты там дают значки."
    return (
        f"Сеанс на катке «{name}» уже начался.\n\n"
        "Когда будешь на месте, отметь визит в Ледовом маршруте. За визиты там дают значки."
    )


def reminder_keyboard(url: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="Отметить визит", web_app=WebAppInfo(url=url))]]
    )


async def checkin_rinks(session: AsyncSession) -> dict[int, int]:
    """arena_id → rink_id только там, где в маршруте правда можно отметиться на сеанс."""
    rinks: dict[int, int] = {}
    for rink_id, venue in (await route_venues(session)).items():
        if venue.center and venue.schedule_mode != "season_closed":
            rinks.setdefault(venue.arena_id, rink_id)
    return rinks


_DUE_WHERE = """
    g.checkin_reminded_at IS NULL
    AND s.status = :active
    AND s.kind = ANY(:kinds)
    AND s.starts_at_utc <= :latest_start
    AND s.starts_at_utc > :earliest_start
    AND s.ends_at_utc > :now
    AND (s.valid_until IS NULL OR s.valid_until >= :now)
    AND COALESCE(c.is_sandbox, false) = false
"""


def _due_params(now: datetime) -> dict[str, Any]:
    return {
        "active": STATUS_ACTIVE,
        "kinds": list(CLIENT_ICE_SESSION_KINDS),
        "earliest_start": now - REMIND_AFTER,
        "latest_start": now + CHECKIN_BEFORE_START,
        "now": now,
    }


async def due_reminders(session: AsyncSession, *, now: datetime, limit: int = BATCH) -> list[dict[str, Any]]:
    params = _due_params(now)
    any_due = await session.scalar(
        text(f"""
            SELECT 1
            FROM ice_sessions s
            JOIN ice_session_goings g ON g.ice_session_id = s.id
            JOIN clients c ON c.id = g.client_id
            WHERE {_DUE_WHERE}
            LIMIT 1
            """),
        params,
    )
    if not any_due:
        return []
    rinks = await checkin_rinks(session)
    if not rinks:
        return []
    rows = (
        await session.execute(
            text(f"""
                WITH due AS (
                    SELECT g.id, g.client_id, g.ice_session_id,
                           {ACCOUNT_KEY_SQL} AS account_key,
                           s.arena_id, s.starts_at_utc,
                           a.name AS arena_name
                    FROM ice_sessions s
                    JOIN ice_session_goings g ON g.ice_session_id = s.id
                    JOIN clients c ON c.id = g.client_id
                    JOIN arenas a ON a.id = s.arena_id
                    WHERE {_DUE_WHERE}
                      AND s.arena_id = ANY(:arenas)
                      AND NOT {route_visit_sql(ACCOUNT_KEY_SQL)}
                ),
                one AS (
                    SELECT DISTINCT ON (d.account_key, d.ice_session_id) d.*
                    FROM due d
                    WHERE d.account_key > 0
                      AND NOT EXISTS (
                        SELECT 1 FROM clients o
                        WHERE o.telegram_id = d.account_key AND COALESCE(o.is_sandbox, false)
                      )
                      AND NOT EXISTS (
                        SELECT 1
                        FROM ice_session_goings done
                        JOIN clients c ON c.id = done.client_id
                        WHERE done.ice_session_id = d.ice_session_id
                          AND done.checkin_reminded_at IS NOT NULL
                          AND {ACCOUNT_KEY_SQL} = d.account_key
                      )
                    ORDER BY d.account_key, d.ice_session_id, d.id
                )
                SELECT * FROM one
                ORDER BY starts_at_utc, id
                LIMIT :lim
                """),
            {**params, "arenas": list(rinks), "lim": int(limit)},
        )
    ).mappings()
    return [{**dict(row), "rink_id": rinks[int(row["arena_id"])]} for row in rows]


async def claim_reminder(session: AsyncSession, *, account_key: int, ice_session_id: int, now: datetime) -> list[int]:
    """Забрать напоминание до отправки. Коммит сразу: после падения процесса второго сообщения не будет."""
    rows = (
        await session.execute(
            text(f"""
                UPDATE ice_session_goings g
                SET checkin_reminded_at = :now
                FROM clients c
                WHERE c.id = g.client_id
                  AND g.ice_session_id = :sid
                  AND g.checkin_reminded_at IS NULL
                  AND {ACCOUNT_KEY_SQL} = :account
                  AND NOT EXISTS (
                    SELECT 1
                    FROM ice_session_goings done
                    JOIN clients c ON c.id = done.client_id
                    WHERE done.ice_session_id = :sid
                      AND done.checkin_reminded_at IS NOT NULL
                      AND {ACCOUNT_KEY_SQL} = :account
                  )
                RETURNING g.id
                """),
            {"now": now, "sid": int(ice_session_id), "account": int(account_key)},
        )
    ).scalars()
    claimed = [int(i) for i in rows]
    await session.commit()
    return claimed


async def release_reminder(session: AsyncSession, ids: list[int]) -> None:
    await session.execute(
        text("UPDATE ice_session_goings SET checkin_reminded_at = NULL WHERE id = ANY(:ids)"),
        {"ids": ids},
    )
    await session.commit()


def _unreachable(exc: Exception) -> bool:
    from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError

    if isinstance(exc, TelegramForbiddenError):
        return True
    return isinstance(exc, TelegramBadRequest) and "chat not found" in str(exc).lower()


def _webapp_base() -> str | None:
    from src.shared.config import get_settings

    base = (get_settings().webapp_base_url or "").strip().rstrip("/")
    return base if base.lower().startswith("https://") else None


async def send_checkin_reminders(session: AsyncSession, bot: Any, *, now: datetime | None = None) -> int:
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    if not within_hours(moment):
        return 0
    base = _webapp_base()
    if base is None or not await reminder_column_ready(session):
        return 0
    sent = 0
    for row in await due_reminders(session, now=moment):
        account = int(row["account_key"])
        sid = int(row["ice_session_id"])
        claimed = await claim_reminder(session, account_key=account, ice_session_id=sid, now=moment)
        if not claimed:
            continue
        try:
            await bot.send_message(
                chat_id=account,
                text=reminder_text(
                    place=str(row["arena_name"] or ""),
                    starts_at=row["starts_at_utc"],
                    now=datetime.now(timezone.utc) if now is None else moment,
                ),
                reply_markup=reminder_keyboard(checkin_url(base, int(row["rink_id"]))),
                disable_web_page_preview=True,
            )
        except Exception as exc:
            if _unreachable(exc):
                logger.info("ice_going_checkin blocked telegram_id=%s", account)
            else:
                await release_reminder(session, claimed)
                logger.warning("ice_going_checkin send failed telegram_id=%s: %s", account, exc)
            continue
        sent += 1
    return sent
