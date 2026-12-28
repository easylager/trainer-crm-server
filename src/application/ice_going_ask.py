"""После сеанса: дошёл ли, сколько народу, какой лёд. Слово — если напишет сам."""

from __future__ import annotations

import html
import logging
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.arena_rating import (
    clean_note,
    going_ask_arena_column_ready,
    public_ice_note_text,
    rating_column_ready,
)
from src.application.ice_going_checkin import has_route_visit
from src.shared.notification_hours import NOTIFICATION_TZ, is_within_notification_hours
from src.shared.public_display import format_clock, format_public_name, short_day_word

logger = logging.getLogger(__name__)

MINSK_TZ = NOTIFICATION_TZ
SEND_AFTER = timedelta(hours=1)
SEND_WINDOW = timedelta(hours=18)
NOTE_WINDOW = timedelta(minutes=15)
BATCH = 20
CB_PREFIX = "ig"

STATUS_SENT = "sent"
STATUS_LOAD = "load"
STATUS_ICE = "ice"
STATUS_NOTE = "note"
STATUS_DONE = "done"
STATUS_MISSED = "missed"
STATUS_BLOCKED = "blocked"

LOAD_CALM = 1
LOAD_OK = 2
LOAD_PACKED = 3

_SCORE_WORD = {1: "единица", 2: "двойка", 3: "тройка", 4: "четвёрка", 5: "пятёрка"}


def due_at_utc(ends_at_utc: datetime) -> datetime:
    """Час после конца сеанса; если это позже 21:30 Минска — на утро в 9:00."""
    from zoneinfo import ZoneInfo

    minsk = ZoneInfo(MINSK_TZ)
    end = ends_at_utc if ends_at_utc.tzinfo else ends_at_utc.replace(tzinfo=timezone.utc)
    due = end.astimezone(minsk) + SEND_AFTER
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
    return f"{day}, {clock}"


def _place(place: str) -> str:
    return html.escape(format_public_name(place) or "каток")


def went_text(*, place: str, when: str) -> str:
    return (
        f"На {_place(place)} стояла отметка «иду» — {html.escape(when)}.\n\n"
        "Сеанс уже прошёл. Получилось выйти на лёд?"
    )


def load_text(*, place: str, when: str) -> str:
    return (
        f"Сеанс на катке «{_place(place)}» {html.escape(when)}. "
        "Сколько было народу?\n"
        "По твоему ответу кто-то выберет, во сколько ехать."
    )


def checked_in_load_text(*, place: str, when: str) -> str:
    return (
        f"Твой визит на каток «{_place(place)}» ({html.escape(when)}) уже засчитан в Ледовом маршруте.\n"
        "Сколько было народу на льду?\n"
        "По твоему ответу кто-то выберет, во сколько ехать."
    )


def ice_text() -> str:
    return (
        "А как лёд?\n"
        "Оценку увидят на карточке катка, когда будут выбирать, куда ехать.\n\n"
        "1 · ямы ··· 5 · как стекло"
    )


def missed_text() -> str:
    return "Бывает. Лёд никуда не денется — заглянем в другой раз."


def score_thanks_text(*, place: str, score: int) -> str:
    word = _SCORE_WORD.get(int(score), "оценка")
    return (
        f"Спасибо, твоя {word} уже на карточке «{_place(place)}».\n"
        "Есть что добавить про лёд или прокат? Нажми «Написать отзыв».\n\n"
        "Можно и не писать, ответ уже учтён."
    )


def note_saved_text(place: str) -> str:
    return f"Записали. Это увидят на карточке «{_place(place)}»."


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
                InlineKeyboardButton(text="Яблоку негде упасть", callback_data=f"{CB_PREFIX}:{ask_id}:3"),
            ],
        ]
    )


def ice_keyboard(ask_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=str(n), callback_data=f"{CB_PREFIX}:{ask_id}:r{n}")
                for n in range(1, 6)
            ]
        ]
    )


def note_keyboard(ask_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Написать отзыв",
                    callback_data=f"{CB_PREFIX}:{ask_id}:w",
                ),
            ]
        ]
    )


def note_prompt_text() -> str:
    return (
        "Пиши отзыв прямо сюда, ответом на это сообщение. "
        "Без ссылок и телефонов, до 400 символов."
    )


def note_rejected_text() -> str:
    return (
        "Такой отзыв не опубликуем: в нём ссылка, телефон или грубые слова. "
        "Перепиши, пожалуйста."
    )


@dataclass(frozen=True)
class NoteSaveOutcome:
    """skip — в обычные хендлеры; reject — сценарий отзыва, текст не принят; ok — на карточке."""

    kind: str
    place: str = ""

    @staticmethod
    def skip() -> NoteSaveOutcome:
        return NoteSaveOutcome("skip")

    @staticmethod
    def reject() -> NoteSaveOutcome:
        return NoteSaveOutcome("reject")

    @staticmethod
    def ok(place: str) -> NoteSaveOutcome:
        return NoteSaveOutcome("ok", place=place)


def parse_callback(data: str) -> tuple[int, str] | None:
    parts = (data or "").split(":")
    if len(parts) != 3 or parts[0] != CB_PREFIX:
        return None
    try:
        ask_id = int(parts[1])
    except ValueError:
        return None
    action = parts[2]
    if action not in ("y", "n", "1", "2", "3", "r1", "r2", "r3", "r4", "r5", "w"):
        return None
    return ask_id, action


_DUE_AT_SQL = """
    (
        WITH end_local AS (
            SELECT (s.ends_at_utc AT TIME ZONE 'Europe/Minsk') AS ts
        ),
        due_raw AS (
            SELECT ts + interval '1 hour' AS due_local FROM end_local
        ),
        due_adj AS (
            SELECT CASE
                WHEN EXTRACT(HOUR FROM due_local) > 21
                     OR (EXTRACT(HOUR FROM due_local) = 21 AND EXTRACT(MINUTE FROM due_local) >= 30)
                THEN date_trunc('day', due_local) + interval '1 day' + interval '9 hours'
                WHEN EXTRACT(HOUR FROM due_local) < 8
                THEN date_trunc('day', due_local) + interval '9 hours'
                ELSE due_local
            END AS due_local
            FROM due_raw
        )
        SELECT (due_local AT TIME ZONE 'Europe/Minsk')
        FROM due_adj
    )
"""


async def _note_prompt_ready(session: AsyncSession) -> bool:
    found = await session.scalar(
        text(
            """
            SELECT 1
            FROM information_schema.columns
            WHERE table_schema = 'public'
              AND table_name = 'ice_going_asks'
              AND column_name = 'note_prompt_at'
            """
        )
    )
    return bool(found)


async def close_stale_notes(session: AsyncSession, *, now: datetime) -> None:
    moment = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    clear_prompt = ", note_prompt_at = NULL" if await _note_prompt_ready(session) else ""
    await session.execute(
        text(
            f"""
            UPDATE ice_going_asks
            SET status = 'done'{clear_prompt}
            WHERE status = 'note'
              AND answered_at IS NOT NULL
              AND answered_at < :cutoff
            """
        ),
        {"cutoff": moment - NOTE_WINDOW},
    )
    await session.commit()


async def due_rows(session: AsyncSession, *, now: datetime, limit: int = BATCH) -> list[dict[str, Any]]:
    now_utc = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    rows = (
        await session.execute(
            text(
                f"""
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
                  AND s.starts_at_utc <= :now_utc
                  AND s.ends_at_utc <= :now_utc
                  AND s.ends_at_utc + interval '1 hour' <= :now_utc
                  AND s.ends_at_utc > :oldest
                  AND {_DUE_AT_SQL} <= :now_utc
                ORDER BY {_DUE_AT_SQL}, s.ends_at_utc
                LIMIT :lim
                """
            ),
            {
                "oldest": now_utc - SEND_WINDOW,
                "now_utc": now_utc,
                "lim": int(limit),
            },
        )
    ).mappings()
    return [dict(row) for row in rows]


async def claim_ask(
    session: AsyncSession,
    *,
    client_id: int,
    ice_session_id: int,
    checked_in_at: datetime | None = None,
) -> int | None:
    """checked_in_at: визит уже подтверждён в маршруте, начинаем сразу с вопроса о загрузке."""
    params: dict[str, Any] = {"cid": int(client_id), "sid": int(ice_session_id)}
    cols, vals = "status", "'sent'"
    if checked_in_at is not None:
        cols, vals = "status, went, answered_at", "'load', true, :answered"
        params["answered"] = checked_in_at
    if await going_ask_arena_column_ready(session):
        insert_sql = f"""
            INSERT INTO ice_going_asks (
                client_id, ice_session_id, arena_id, session_weekday, session_starts_hhmm, {cols}
            )
            SELECT :cid,
                   s.id,
                   s.arena_id,
                   EXTRACT(ISODOW FROM s.local_date)::int - 1,
                   to_char(s.starts_at_local, 'HH24:MI'),
                   {vals}
            FROM ice_sessions s
            WHERE s.id = :sid
            ON CONFLICT (client_id, ice_session_id) DO NOTHING
            RETURNING id
        """
    else:
        insert_sql = f"""
            INSERT INTO ice_going_asks (client_id, ice_session_id, {cols})
            VALUES (:cid, :sid, {vals})
            ON CONFLICT (client_id, ice_session_id) DO NOTHING
            RETURNING id
        """
    row = (await session.execute(text(insert_sql), params)).first()
    await session.flush()
    return int(row[0]) if row else None


async def mark_sent(session: AsyncSession, ask_id: int, *, message_id: int | None, now: datetime) -> None:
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


async def load_ask_for_telegram(session: AsyncSession, ask_id: int, telegram_id: int) -> dict[str, Any] | None:
    if await going_ask_arena_column_ready(session):
        load_sql = """
            SELECT k.id, k.status, k.went, k.load_level, k.ice_score,
                   a.name AS arena_name,
                   s.local_date, s.starts_at_local, s.ends_at_local
            FROM ice_going_asks k
            JOIN clients c ON c.id = k.client_id
            JOIN arenas a ON a.id = k.arena_id
            LEFT JOIN ice_sessions s ON s.id = k.ice_session_id
            WHERE k.id = :id AND c.telegram_id = :tid
        """
    else:
        load_sql = """
            SELECT k.id, k.status, k.went, k.load_level, k.ice_score,
                   a.name AS arena_name,
                   s.local_date, s.starts_at_local, s.ends_at_local
            FROM ice_going_asks k
            JOIN clients c ON c.id = k.client_id
            JOIN ice_sessions s ON s.id = k.ice_session_id
            JOIN arenas a ON a.id = s.arena_id
            WHERE k.id = :id AND c.telegram_id = :tid
        """
    row = (
        await session.execute(
            text(load_sql),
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
    status = STATUS_LOAD if went else STATUS_MISSED
    await session.execute(
        text(
            """
            UPDATE ice_going_asks
            SET status = :status, went = :went, answered_at = :now
            WHERE id = :id AND status = 'sent'
            """
        ),
        {"id": int(ask_id), "status": status, "went": went, "now": now},
    )
    await session.commit()
    row["status"] = status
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
            SET status = 'ice', load_level = :lv, answered_at = :now
            WHERE id = :id AND status = 'load'
            """
        ),
        {"id": int(ask_id), "lv": int(level), "now": now},
    )
    await session.commit()
    row["status"] = STATUS_ICE
    row["load_level"] = int(level)
    return row


async def answer_score(
    session: AsyncSession, ask_id: int, telegram_id: int, *, score: int, now: datetime
) -> dict[str, Any] | None:
    if score not in (1, 2, 3, 4, 5):
        return None
    row = await load_ask_for_telegram(session, ask_id, telegram_id)
    if row is None or row["status"] != STATUS_ICE:
        return row
    await session.execute(
        text(
            """
            UPDATE ice_going_asks
            SET status = 'note', ice_score = :score, answered_at = :now
            WHERE id = :id AND status = 'ice'
            """
        ),
        {"id": int(ask_id), "score": int(score), "now": now},
    )
    await session.commit()
    row["status"] = STATUS_NOTE
    row["ice_score"] = int(score)
    return row


async def mark_note_prompt(
    session: AsyncSession, ask_id: int, telegram_id: int, *, message_id: int | None
) -> None:
    if message_id is None or not await _note_prompt_ready(session):
        return
    await session.execute(
        text(
            """
            UPDATE ice_going_asks k
            SET note_prompt_message_id = :mid
            FROM clients c
            WHERE k.id = :id
              AND c.id = k.client_id
              AND c.telegram_id = :tid
              AND k.status = 'note'
            """
        ),
        {"id": int(ask_id), "mid": int(message_id), "tid": int(telegram_id)},
    )
    await session.commit()


async def save_note(
    session: AsyncSession,
    telegram_id: int,
    raw: str,
    *,
    now: datetime,
    reply_to_message_id: int | None = None,
) -> NoteSaveOutcome:
    """Отзыв только ответом на сообщение бота с подсказкой (ForceReply), в окне 15 минут."""
    if not await rating_column_ready(session):
        return NoteSaveOutcome.skip()
    if not await _note_prompt_ready(session):
        return NoteSaveOutcome.skip()
    moment = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    if await going_ask_arena_column_ready(session):
        pending_sql = """
            SELECT k.id,
                   k.answered_at,
                   k.note_prompt_at,
                   k.note_prompt_message_id,
                   a.name AS arena_name
            FROM ice_going_asks k
            JOIN clients c ON c.id = k.client_id
            JOIN arenas a ON a.id = k.arena_id
            WHERE c.telegram_id = :tid
              AND k.status = 'note'
              AND k.ice_note IS NULL
            ORDER BY k.answered_at DESC NULLS LAST, k.id DESC
            LIMIT 1
        """
    else:
        pending_sql = """
            SELECT k.id,
                   k.answered_at,
                   k.note_prompt_at,
                   k.note_prompt_message_id,
                   a.name AS arena_name
            FROM ice_going_asks k
            JOIN clients c ON c.id = k.client_id
            JOIN ice_sessions s ON s.id = k.ice_session_id
            JOIN arenas a ON a.id = s.arena_id
            WHERE c.telegram_id = :tid
              AND k.status = 'note'
              AND k.ice_note IS NULL
            ORDER BY k.answered_at DESC NULLS LAST, k.id DESC
            LIMIT 1
        """
    row = (
        await session.execute(
            text(pending_sql),
            {"tid": int(telegram_id)},
        )
    ).mappings().first()
    if row is None:
        return NoteSaveOutcome.skip()
    answered = row.get("answered_at")
    if not isinstance(answered, datetime):
        return NoteSaveOutcome.skip()
    if moment - answered > NOTE_WINDOW:
        return NoteSaveOutcome.skip()

    prompt_mid = row.get("note_prompt_message_id")
    if (
        reply_to_message_id is None
        or prompt_mid is None
        or int(reply_to_message_id) != int(prompt_mid)
    ):
        return NoteSaveOutcome.skip()

    note = public_ice_note_text(raw)
    if note is None:
        if clean_note(raw) is None:
            return NoteSaveOutcome.skip()
        return NoteSaveOutcome.reject()

    saved = (
        await session.execute(
            text(
                """
                UPDATE ice_going_asks
                SET ice_note = :note,
                    status = 'done',
                    answered_at = :now,
                    note_prompt_at = NULL
                WHERE id = :id AND status = 'note' AND ice_note IS NULL
                RETURNING id
                """
            ),
            {"id": int(row["id"]), "note": note, "now": moment},
        )
    ).first()
    if saved is None:
        await session.rollback()
        return NoteSaveOutcome.skip()
    await session.commit()
    return NoteSaveOutcome.ok(str(row["arena_name"] or ""))


async def send_due(session: AsyncSession, bot: Any, *, now: datetime | None = None) -> int:
    """Отправить первый вопрос. Пока нет колонки оценки — молчим, остальной бот не трогаем."""
    if not await rating_column_ready(session):
        return 0
    moment = now or datetime.now(timezone.utc)
    await close_stale_notes(session, now=moment)
    if not is_within_notification_hours():
        return 0
    from zoneinfo import ZoneInfo

    today = moment.astimezone(ZoneInfo(MINSK_TZ)).date()
    sent = 0
    for row in await due_rows(session, now=moment):
        client_id, session_id = int(row["client_id"]), int(row["ice_session_id"])
        checked_in = await has_route_visit(session, client_id=client_id, ice_session_id=session_id)
        ask_id = await claim_ask(
            session, client_id=client_id, ice_session_id=session_id, checked_in_at=moment if checked_in else None
        )
        if ask_id is None:
            continue
        when = when_line(row["local_date"], row["starts_at_local"], row["ends_at_local"], today=today)
        place = str(row["arena_name"] or "")
        if checked_in:
            body, markup = checked_in_load_text(place=place, when=when), load_keyboard(ask_id)
        else:
            body, markup = went_text(place=place, when=when), went_keyboard(ask_id)
        try:
            msg = await bot.send_message(
                chat_id=int(row["telegram_id"]),
                text=body,
                reply_markup=markup,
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
