"""После «Я иду»: вопрос «дошёл?» и загрузка."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text

from src.application.ice_going_ask import (
    LOAD_PACKED,
    STATUS_ICE,
    STATUS_LOAD,
    STATUS_MISSED,
    answer_load,
    answer_went,
    due_at_utc,
    ice_text,
    load_text,
    parse_callback,
    score_thanks_text,
    send_due,
    went_text,
    when_line,
)
from tests.api.test_ice_session_going import _client_row, _rink_and_session, _tid

MINSK = ZoneInfo("Europe/Minsk")


def test_due_after_evening_moves_to_morning() -> None:
    end = datetime(2026, 12, 4, 20, 45, tzinfo=MINSK)
    due = due_at_utc(end.astimezone(timezone.utc)).astimezone(MINSK)
    assert due.hour == 9 and due.date().day == 5


def test_due_afternoon_is_one_hour() -> None:
    end = datetime(2026, 12, 4, 16, 0, tzinfo=MINSK)
    due = due_at_utc(end.astimezone(timezone.utc)).astimezone(MINSK)
    assert due.hour == 17 and due.minute == 0


def test_copy_and_callback() -> None:
    went = went_text(place="ТЦ Замок", when="сегодня 19:15–20:00")
    assert "отметка «иду»" in went and "Получилось выйти на лёд" in went
    assert "отмечался" not in went and "Дошёл" not in went
    crowd = load_text(place="Замок", when="вчера, 19:15–20:00")
    assert "Сеанс на катке «Замок»" in crowd
    assert "Ты был" not in crowd
    assert "Сколько было народу?" in crowd
    assert "ямы" in ice_text() and "как стекло" in ice_text()
    assert "четвёрка" in score_thanks_text(place="Замок", score=4)
    assert parse_callback("ig:12:y") == (12, "y")
    assert parse_callback("ig:12:x") is None
    assert "вчера, 19:15–20:00" == when_line(
        datetime(2026, 12, 3, tzinfo=MINSK).date(),
        "19:15",
        "20:00",
        today=datetime(2026, 12, 4, tzinfo=MINSK).date(),
    )


async def _ensure_asks(db_session) -> None:
    await db_session.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS ice_going_asks (
              id BIGSERIAL PRIMARY KEY,
              client_id INTEGER NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
              ice_session_id INTEGER REFERENCES ice_sessions(id) ON DELETE SET NULL,
              arena_id INTEGER REFERENCES arenas(id) ON DELETE CASCADE,
              session_weekday SMALLINT,
              session_starts_hhmm VARCHAR(5),
              status VARCHAR(16) NOT NULL DEFAULT 'sent',
              went BOOLEAN,
              load_level SMALLINT,
              ice_score SMALLINT,
              ice_note VARCHAR(400),
              telegram_message_id BIGINT,
              note_prompt_message_id BIGINT,
              note_prompt_at TIMESTAMPTZ,
              sent_at TIMESTAMPTZ,
              answered_at TIMESTAMPTZ,
              created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
              CONSTRAINT uq_ice_going_asks_client_session UNIQUE (client_id, ice_session_id)
            )
            """
        )
    )
    for stmt in (
        "ALTER TABLE ice_going_asks ADD COLUMN IF NOT EXISTS arena_id INTEGER",
        "ALTER TABLE ice_going_asks ADD COLUMN IF NOT EXISTS session_weekday SMALLINT",
        "ALTER TABLE ice_going_asks ADD COLUMN IF NOT EXISTS session_starts_hhmm VARCHAR(5)",
        "ALTER TABLE ice_going_asks ADD COLUMN IF NOT EXISTS ice_score SMALLINT",
        "ALTER TABLE ice_going_asks ADD COLUMN IF NOT EXISTS ice_note VARCHAR(400)",
        "ALTER TABLE ice_going_asks ADD COLUMN IF NOT EXISTS note_prompt_message_id BIGINT",
        "ALTER TABLE ice_going_asks ADD COLUMN IF NOT EXISTS note_prompt_at TIMESTAMPTZ",
    ):
        await db_session.execute(text(stmt))
    await db_session.commit()


def _afternoon() -> datetime:
    """17:00 Минска: due через час не уезжает на утро (стенка 21:30)."""
    return datetime(2026, 12, 4, 14, 0, tzinfo=timezone.utc)


@pytest.mark.asyncio
async def test_send_then_went_and_load(app_use_test_db, db_session, monkeypatch) -> None:
    await _ensure_asks(db_session)
    monkeypatch.setattr("src.application.ice_going_ask.is_within_notification_hours", lambda: True)
    tid = _tid()
    client_id = await _client_row(db_session, telegram_id=tid)
    arena_id, sid = await _rink_and_session(db_session)
    now = _afternoon()
    ended = now - timedelta(hours=2)
    await db_session.execute(
        text(
            """
            UPDATE ice_sessions
            SET starts_at_utc = :s, ends_at_utc = :e, local_date = :d
            WHERE id = :id
            """
        ),
        {"s": ended - timedelta(minutes=45), "e": ended, "d": ended.astimezone(MINSK).date(), "id": sid},
    )
    await db_session.execute(
        text("INSERT INTO ice_session_goings (client_id, ice_session_id) VALUES (:c, :s)"),
        {"c": client_id, "s": sid},
    )
    await db_session.commit()

    bot = AsyncMock()
    bot.send_message = AsyncMock(return_value=SimpleNamespace(message_id=77))
    n = await send_due(db_session, bot, now=now)
    assert n == 1
    bot.send_message.assert_awaited_once()
    body = bot.send_message.await_args.kwargs["text"]
    assert "Получилось выйти на лёд" in body
    ask_id = int(
        (
            await db_session.execute(text("SELECT id FROM ice_going_asks WHERE ice_session_id = :s"), {"s": sid})
        ).scalar_one()
    )

    went = await answer_went(db_session, ask_id, tid, went=True, now=now)
    assert went and went["status"] == STATUS_LOAD
    load = await answer_load(db_session, ask_id, tid, level=LOAD_PACKED, now=now)
    assert load and load["status"] == STATUS_ICE and load["load_level"] == LOAD_PACKED

    again = await send_due(db_session, bot, now=now)
    assert again == 0


@pytest.mark.asyncio
async def test_did_not_go(app_use_test_db, db_session, monkeypatch) -> None:
    await _ensure_asks(db_session)
    monkeypatch.setattr("src.application.ice_going_ask.is_within_notification_hours", lambda: True)
    tid = _tid()
    client_id = await _client_row(db_session, telegram_id=tid)
    _, sid = await _rink_and_session(db_session)
    now = _afternoon()
    ended = now - timedelta(hours=2)
    await db_session.execute(
        text("UPDATE ice_sessions SET starts_at_utc = :s, ends_at_utc = :e WHERE id = :id"),
        {"s": ended - timedelta(minutes=45), "e": ended, "id": sid},
    )
    await db_session.execute(
        text("INSERT INTO ice_session_goings (client_id, ice_session_id) VALUES (:c, :s)"),
        {"c": client_id, "s": sid},
    )
    await db_session.commit()
    bot = AsyncMock()
    bot.send_message = AsyncMock(return_value=SimpleNamespace(message_id=1))
    assert await send_due(db_session, bot, now=now) == 1
    ask_id = int(
        (
            await db_session.execute(
                text("SELECT id FROM ice_going_asks WHERE ice_session_id = :s"), {"s": sid}
            )
        ).scalar_one()
    )
    row = await answer_went(db_session, ask_id, tid, went=False, now=datetime.now(timezone.utc))
    assert row and row["status"] == STATUS_MISSED
