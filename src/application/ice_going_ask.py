"""После сеанса спросить тех, кто жал «Я иду»: дошёл ли, сколько народу."""

from __future__ import annotations

import html
import logging
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from src.shared.notification_hours import NOTIFICATION_TZ, is_within_notification_hours
from src.shared.public_display import format_clock, format_public_name, short_day_word

logger = logging.getLogger(__name__)

MINSK = ZoneInfo(NOTIFICATION_TZ)
SEND_AFTER = timedelta(hours=1)
SEND_WINDOW = timedelta(hours=18)
BATCH = 20
CB_PREFIX = "ig"

STATUS_SENT = "sent"
STATUS_LOAD = "load"
STATUS_DONE = "done"
STATUS_MISSED = "missed"
STATUS_BLOCKED = "blocked"

LOAD_CALM = 1
LOAD_OK = 2
LOAD_PACKED = 3


def due_at_utc(ends_at_utc: datetime) -> datetime:
    """Час после конца сеанса; если это позже 21:30 Минска — на утро в 9:00."""
    end = ends_at_utc if ends_at_utc.tzinfo else ends_at_utc.replace(tzinfo=timezone.utc)
    due = end.astimezone(MINSK) + SEND_AFTER
    if due.hour > 21 or (due.hour == 21 and due.minute >= 30):
        due = (due + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
    elif due.hour < 8:
        due = due.replace(hour=9, minute=0, second=0, microsecond=0)
    return due.astimezone(timezone.utc)


def _clock(value: time | str) -> str:
    if isinstance(value, time):
        return format_clock(f"{value.hour}:{value.minute:02d}")
    return format_clock(str(value))


def when_line(
    local_date: date,
    starts_at_local: time | str,
    ends_at_local: time | str,
    *,
    today: date,
) -> str:
    clock = f"{_clock(starts_at_local)}–{_clock(ends_at_local)}"
    if local_date == today:
        day = "сегодня"
    elif local_date == today - timedelta(days=1):
        day = "вчера"
    else:
        day = short_day_word(local_date, today=today)
    return f"{day} {clock}"


def went_text(*, place: str, when: str) -> str:
    name = html.escape(format_public_name(place) or "каток")
    when_h = html.escape(when)
    return (
        f"На {name} стояла отметка «иду» — {when_h}.\n\n"
        "Сеанс уже прошёл. Получилось выйти на лёд?"
    )


def load_text(*, place: str, when: str) -> str:
    name = html.escape(format_public_name(place) or "каток")
    return (
        f"Хорошо, что получилось. {name}, {html.escape(when)}.\n\n"
        "Как народу было? Чтобы другим было проще выбрать час."
    )


def missed_text(*, place: str, when: str) -> str:
    del place, when
    return "Бывает. Лёд никуда не денется — заглянем в другой раз."


def thanks_text(*, place: str, when: str, load_level: int) -> str:
    del place, when
    if load_level == LOAD_CALM:
        return "Спасибо. Свободно — хороший час, если хочется воздуха, а не очереди."
    if load_level == LOAD_PACKED:
        return "Спасибо. Яблоку негде упасть. В этот час лучше не ждать пустого катка."
    return "Спасибо. Народу в меру — как обычно на этом льду."


def went_keyboard(ask_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Получилось", callback_data=f"{CB_PREFIX}:{ask_id}:y"),
                InlineKeyboardButton(text="Не вышло", callback_data=f"{CB_PREFIX}:{ask_id}:n"),
            ]
        ]
    )


def load_keyboard(ask_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Свободно", callback_data=f"{CB_PREFIX}:{ask_id}:1"),
                InlineKeyboardButton(text="Нормально", callback_data=f"{CB_PREFIX}:{ask_id}:2"),
            ],
            [
                InlineKeyboardButton(
                    text="Яблоку негде упасть", callback_data=f"{CB_PREFIX}:{ask_id}:3"
                ),
            ],
        ]
    )


def parse_callback(data: str) -> tuple[int, str] | None:
    parts = (data or "").split(":")
    if len(parts) != 3 or parts[0] != CB_PREFIX:
        return None
    try:
        ask_id = int(parts[1])
    except ValueError:
        return None
    action = parts[2]
    if action not in ("y", "n", "1", "2", "3"):
        return None
    return ask_id, action


async def due_rows(session: AsyncSession, *, now: datetime, limit: int = BATCH) -> list[dict[str, Any]]:
    now_utc = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    rows = (
        await session.execute(
            text(
                """
                SELECT g.client_id,
                       g.ice_session_id,
                       c.telegram_id,
                       a.name AS arena_name,
                       s.local_date,
                       s.starts_at_local,
                       s.ends_at_local,
                       s.ends_at_utc
                FROM ice_session_goings g
                JOIN clients c ON c.id = g.client_id
                JOIN ice_sessions s ON s.id = g.ice_session_id
                JOIN arenas a ON a.id = s.arena_id
                LEFT JOIN ice_going_asks k
                  ON k.client_id = g.client_id AND k.ice_session_id = g.ice_session_id
                WHERE k.id IS NULL
                  AND c.telegram_id IS NOT NULL
                  AND COALESCE(c.is_sandbox, false) = false
                  AND s.ends_at_utc <= :cutoff
                  AND s.ends_at_utc > :oldest
                ORDER BY s.ends_at_utc
                LIMIT :lim
                """
            ),
            {
                "cutoff": now_utc - SEND_AFTER,
                "oldest": now_utc - SEND_WINDOW,
                "lim": int(limit),
            },
        )
    ).mappings()
    out: list[dict[str, Any]] = []
    for row in rows:
        due = due_at_utc(row["ends_at_utc"])
        if due > now_utc:
            continue
        out.append(dict(row))
    return out


async def claim_ask(session: AsyncSession, *, client_id: int, ice_session_id: int) -> int | None:
    row = (
        await session.execute(
            text(
                """
                INSERT INTO ice_going_asks (client_id, ice_session_id, status)
                VALUES (:cid, :sid, 'sent')
                ON CONFLICT (client_id, ice_session_id) DO NOTHING
                RETURNING id
                """
            ),
            {"cid": int(client_id), "sid": int(ice_session_id)},
        )
    ).first()
    await session.flush()
    return int(row[0]) if row else None


async def mark_sent(
    session: AsyncSession, ask_id: int, *, message_id: int | None, now: datetime
) -> None:
    await session.execute(
        text(
            """
            UPDATE ice_going_asks
            SET sent_at = :now, telegram_message_id = :mid
            WHERE id = :id
            """
        ),
        {"id": int(ask_id), "now": now, "mid": message_id},
    )
    await session.commit()


async def mark_blocked(session: AsyncSession, ask_id: int) -> None:
    await session.execute(
        text("UPDATE ice_going_asks SET status = 'blocked' WHERE id = :id"),
        {"id": int(ask_id)},
    )
    await session.commit()


async def drop_ask(session: AsyncSession, ask_id: int) -> None:
    await session.execute(text("DELETE FROM ice_going_asks WHERE id = :id"), {"id": int(ask_id)})
    await session.commit()


async def load_ask_for_telegram(
    session: AsyncSession, ask_id: int, telegram_id: int
) -> dict[str, Any] | None:
    row = (
        await session.execute(
            text(
                """
                SELECT k.id, k.status, k.went, k.load_level,
                       a.name AS arena_name,
                       s.local_date, s.starts_at_local, s.ends_at_local
                FROM ice_going_asks k
                JOIN clients c ON c.id = k.client_id
                JOIN ice_sessions s ON s.id = k.ice_session_id
                JOIN arenas a ON a.id = s.arena_id
                WHERE k.id = :id AND c.telegram_id = :tid
                """
            ),
            {"id": int(ask_id), "tid": int(telegram_id)},
        )
    ).mappings().first()
    return dict(row) if row else None


async def answer_went(
    session: AsyncSession, ask_id: int, telegram_id: int, *, went: bool, now: datetime
) -> dict[str, Any] | None:
    row = await load_ask_for_telegram(session, ask_id, telegram_id)
    if row is None or row["status"] != STATUS_SENT:
        return row
    if went:
        await session.execute(
            text(
                """
                UPDATE ice_going_asks
                SET status = 'load', went = true, answered_at = :now
                WHERE id = :id
                """
            ),
            {"id": int(ask_id), "now": now},
        )
    else:
        await session.execute(
            text(
                """
                UPDATE ice_going_asks
                SET status = 'missed', went = false, answered_at = :now
                WHERE id = :id
                """
            ),
            {"id": int(ask_id), "now": now},
        )
    await session.commit()
    row["status"] = STATUS_LOAD if went else STATUS_MISSED
    row["went"] = went
    return row


async def answer_load(
    session: AsyncSession, ask_id: int, telegram_id: int, *, level: int, now: datetime
) -> dict[str, Any] | None:
    if level not in (LOAD_CALM, LOAD_OK, LOAD_PACKED):
        return None
    row = await load_ask_for_telegram(session, ask_id, telegram_id)
    if row is None or row["status"] != STATUS_LOAD:
        return row
    await session.execute(
        text(
            """
            UPDATE ice_going_asks
            SET status = 'done', load_level = :lv, answered_at = :now
            WHERE id = :id
            """
        ),
        {"id": int(ask_id), "lv": int(level), "now": now},
    )
    await session.commit()
    row["status"] = STATUS_DONE
    row["load_level"] = int(level)
    return row


async def send_due(session: AsyncSession, bot: Any, *, now: datetime | None = None) -> int:
    """Отправить первый вопрос. Возвращает число ушедших сообщений."""
    if not is_within_notification_hours():
        return 0
    moment = now or datetime.now(timezone.utc)
    today = moment.astimezone(MINSK).date()
    sent = 0
    for row in await due_rows(session, now=moment):
        ask_id = await claim_ask(session, client_id=int(row["client_id"]), ice_session_id=int(row["ice_session_id"]))
        if ask_id is None:
            continue
        when = when_line(row["local_date"], row["starts_at_local"], row["ends_at_local"], today=today)
        text_body = went_text(place=str(row["arena_name"] or ""), when=when)
        try:
            msg = await bot.send_message(
                chat_id=int(row["telegram_id"]),
                text=text_body,
                reply_markup=went_keyboard(ask_id),
                disable_web_page_preview=True,
            )
        except Exception as exc:
            from aiogram.exceptions import TelegramForbiddenError

            if isinstance(exc, TelegramForbiddenError):
                await mark_blocked(session, ask_id)
                logger.info("ice_going_ask blocked telegram_id=%s", row["telegram_id"])
            else:
                await drop_ask(session, ask_id)
                logger.warning("ice_going_ask send failed telegram_id=%s: %s", row["telegram_id"], exc)
            continue
        mid = getattr(msg, "message_id", None)
        await mark_sent(session, ask_id, message_id=int(mid) if mid else None, now=moment)
        sent += 1
    return sent
