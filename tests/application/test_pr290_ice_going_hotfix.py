"""Хотфикс PR #290: осознанный отзыв, TTL, очередь опросов."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text

from src.application.arena_rating import public_ice_note_text, public_ice_rating
from src.application.session_load import invalidate_session_load_cache
from src.application.ice_going_ask import (
    LOAD_PACKED,
    NoteSaveOutcome,
    answer_load,
    answer_score,
    answer_went,
    due_at_utc,
    due_rows,
    save_note,
    send_due,
)
from src.ingestion.ttl import purge_ice_scrape_ttl
from tests.api.test_ice_session_going import _client_row, _rink_and_session, _tid

MINSK = ZoneInfo("Europe/Minsk")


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
    invalidate_session_load_cache()
    await db_session.execute(
        text(
            """
            DO $$ DECLARE r record;
            BEGIN
              FOR r IN
                SELECT conname
                FROM pg_constraint
                WHERE conrelid = 'ice_going_asks'::regclass
                  AND contype = 'f'
                  AND confrelid = 'ice_sessions'::regclass
              LOOP
                EXECUTE format('ALTER TABLE ice_going_asks DROP CONSTRAINT %I', r.conname);
              END LOOP;
            END $$;
            """
        )
    )
    await db_session.execute(text("ALTER TABLE ice_going_asks ALTER COLUMN ice_session_id DROP NOT NULL"))
    await db_session.execute(
        text(
            """
            ALTER TABLE ice_going_asks
            ADD CONSTRAINT ice_going_asks_ice_session_id_fkey
            FOREIGN KEY (ice_session_id) REFERENCES ice_sessions(id) ON DELETE SET NULL
            """
        )
    )
    await db_session.commit()


async def _full_ask_flow(db_session, *, tid: int) -> tuple[int, int, int]:
    client_id = await _client_row(db_session, telegram_id=tid)
    arena_id, sid = await _rink_and_session(db_session)
    await db_session.execute(
        text(
            """
            INSERT INTO ice_going_asks (
                client_id, ice_session_id, arena_id, session_weekday, session_starts_hhmm, status
            )
            SELECT :c, s.id, s.arena_id,
                   EXTRACT(ISODOW FROM s.local_date)::int - 1,
                   to_char(s.starts_at_local, 'HH24:MI'),
                   'sent'
            FROM ice_sessions s WHERE s.id = :s
            RETURNING id
            """
        ),
        {"c": client_id, "s": sid},
    )
    ask_id = int(
        (
            await db_session.execute(
                text("SELECT id FROM ice_going_asks WHERE ice_session_id = :s"), {"s": sid}
            )
        ).scalar_one()
    )
    await db_session.commit()
    return ask_id, arena_id, sid


def test_public_note_filters() -> None:
    assert public_ice_note_text("лёд ровный") == "лёд ровный"
    assert public_ice_note_text("заходите на https://spam.example/x") is None
    assert public_ice_note_text("пиши в @badactor") is None
    assert public_ice_note_text("сайт катка example.by/ice") is None
    assert public_ice_note_text("+375 29 123 45 67") is None
    assert public_ice_note_text("полный пиздец на входе") is None
    for blocked in ("ебаный", "охуенно", "заебись", "нахуй", "похуй", "пиздецовый"):
        assert public_ice_note_text(f"каток {blocked}") is None
    for safe in ("тебе", "себе", "ребёнок", "лебедь"):
        assert public_ice_note_text(f"лед {safe} понравился") == f"лед {safe} понравился"


@pytest.mark.asyncio
async def test_save_note_skips_without_intent(db_session) -> None:
    await _ensure_asks(db_session)
    tid = _tid()
    ask_id, _, _ = await _full_ask_flow(db_session, tid=tid)
    now = datetime.now(timezone.utc)
    await answer_went(db_session, ask_id, tid, went=True, now=now)
    await answer_load(db_session, ask_id, tid, level=LOAD_PACKED, now=now)
    await answer_score(db_session, ask_id, tid, score=5, now=now)
    out = await save_note(db_session, tid, "случайный текст брони", now=now)
    assert out.kind == "skip"


@pytest.mark.asyncio
async def test_save_note_only_as_reply_to_prompt(db_session) -> None:
    await _ensure_asks(db_session)
    tid = _tid()
    ask_id, _, _ = await _full_ask_flow(db_session, tid=tid)
    now = datetime.now(timezone.utc)
    await answer_went(db_session, ask_id, tid, went=True, now=now)
    await answer_load(db_session, ask_id, tid, level=LOAD_PACKED, now=now)
    await answer_score(db_session, ask_id, tid, score=4, now=now)
    await db_session.execute(
        text("UPDATE ice_going_asks SET note_prompt_message_id = 5555 WHERE id = :id"),
        {"id": ask_id},
    )
    await db_session.commit()
    assert (await save_note(db_session, tid, "ровный лёд", now=now)).kind == "skip"
    out = await save_note(db_session, tid, "ровный лёд", now=now, reply_to_message_id=5555)
    assert out.kind == "ok"


@pytest.mark.asyncio
async def test_save_note_via_reply_message_id(db_session) -> None:
    await _ensure_asks(db_session)
    tid = _tid()
    ask_id, arena_id, _ = await _full_ask_flow(db_session, tid=tid)
    now = datetime.now(timezone.utc)
    await answer_went(db_session, ask_id, tid, went=True, now=now)
    await answer_load(db_session, ask_id, tid, level=LOAD_PACKED, now=now)
    await answer_score(db_session, ask_id, tid, score=3, now=now)
    await db_session.execute(
        text("UPDATE ice_going_asks SET note_prompt_message_id = 4242 WHERE id = :id"),
        {"id": ask_id},
    )
    await db_session.commit()
    out = await save_note(db_session, tid, "нормально каталось", now=now, reply_to_message_id=4242)
    assert out.kind == "ok"
    rating = await public_ice_rating(db_session, arena_id, now=now)
    assert rating and rating["notes"][0]["text"] == "нормально каталось"


@pytest.mark.asyncio
async def test_going_asks_survive_session_ttl(db_session) -> None:
    await _ensure_asks(db_session)
    tid = _tid()
    ask_id, arena_id, sid = await _full_ask_flow(db_session, tid=tid)
    now = datetime.now(timezone.utc)
    await answer_went(db_session, ask_id, tid, went=True, now=now)
    await answer_load(db_session, ask_id, tid, level=LOAD_PACKED, now=now)
    await answer_score(db_session, ask_id, tid, score=5, now=now)
    await db_session.execute(
        text("UPDATE ice_going_asks SET note_prompt_message_id = 7777 WHERE id = :id"),
        {"id": ask_id},
    )
    await db_session.commit()
    assert (
        await save_note(db_session, tid, "держит", now=now, reply_to_message_id=7777)
    ).kind == "ok"
    aged_end = now - timedelta(days=20)
    await db_session.execute(
        text("UPDATE ice_sessions SET starts_at_utc = :s, ends_at_utc = :e WHERE id = :id"),
        {"s": aged_end - timedelta(minutes=45), "e": aged_end, "id": sid},
    )
    await db_session.commit()
    await purge_ice_scrape_ttl(db_session, now=now)
    row = (
        await db_session.execute(
            text("SELECT ice_score, ice_note, arena_id FROM ice_going_asks WHERE id = :id"),
            {"id": ask_id},
        )
    ).one()
    assert row[0] == 5 and row[1] == "держит" and row[2] == arena_id
    rating = await public_ice_rating(db_session, arena_id, now=now)
    assert rating is not None and rating["count"] == 1


@pytest.mark.asyncio
async def test_due_rows_prefers_morning_over_stale_evening(app_use_test_db, db_session, monkeypatch) -> None:
    await _ensure_asks(db_session)
    monkeypatch.setattr("src.application.ice_going_ask.is_within_notification_hours", lambda: True)
    morning_tid = _tid()
    evening_tid = _tid()
    morning_cid = await _client_row(db_session, telegram_id=morning_tid)
    evening_cid = await _client_row(db_session, telegram_id=evening_tid)
    arena_id, morning_sid = await _rink_and_session(db_session)
    evening_end = datetime(2026, 12, 6, 20, 45, tzinfo=MINSK).astimezone(timezone.utc)
    evening_sid = int(
        (
            await db_session.execute(
                text(
                    """
                    INSERT INTO ice_sessions (
                        arena_id, kind, status, starts_at_utc, ends_at_utc,
                        starts_at_local, ends_at_local, local_date, schedule_basis, currency_code
                    )
                    VALUES (
                        :a, 'public_skate', 'active', :s, :e,
                        '20:00', '20:45', :d, 'live', 'BYN'
                    )
                    RETURNING id
                    """
                ),
                {
                    "a": arena_id,
                    "s": evening_end - timedelta(minutes=45),
                    "e": evening_end,
                    "d": evening_end.astimezone(MINSK).date(),
                },
            )
        ).scalar_one()
    )

    now = datetime(2026, 12, 7, 5, 0, tzinfo=timezone.utc)
    morning_end = datetime(2026, 12, 7, 7, 0, tzinfo=MINSK).astimezone(timezone.utc)
    assert due_at_utc(evening_end) > now
    assert due_at_utc(morning_end) <= now

    for sid, end, cid in (
        (evening_sid, evening_end, evening_cid),
        (morning_sid, morning_end, morning_cid),
    ):
        await db_session.execute(
            text(
                """
                UPDATE ice_sessions
                SET starts_at_utc = :s, ends_at_utc = :e, local_date = :d, status = 'active'
                WHERE id = :id
                """
            ),
            {
                "s": end - timedelta(minutes=45),
                "e": end,
                "d": end.astimezone(MINSK).date(),
                "id": sid,
            },
        )
        await db_session.execute(
            text("INSERT INTO ice_session_goings (client_id, ice_session_id) VALUES (:c, :s)"),
            {"c": cid, "s": sid},
        )
    await db_session.commit()

    due = await due_rows(db_session, now=now, limit=20)
    due_sids = {int(r["ice_session_id"]) for r in due}
    assert morning_sid in due_sids
    assert evening_sid not in due_sids

    bot = AsyncMock()
    bot.send_message = AsyncMock(return_value=SimpleNamespace(message_id=1))
    sent = await send_due(db_session, bot, now=now)
    assert sent == 1
    got_tid = int(bot.send_message.await_args.kwargs["chat_id"])
    assert got_tid == morning_tid


@pytest.mark.asyncio
async def test_future_going_not_polled_before_end_plus_hour(db_session) -> None:
    await _ensure_asks(db_session)
    tid = _tid()
    client_id = await _client_row(db_session, telegram_id=tid)
    arena_id, _ = await _rink_and_session(db_session)
    now = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
    start = now + timedelta(hours=2)
    end = start + timedelta(minutes=45)
    future_sid = int(
        (
            await db_session.execute(
                text(
                    """
                    INSERT INTO ice_sessions (
                        arena_id, kind, status, starts_at_utc, ends_at_utc,
                        starts_at_local, ends_at_local, local_date, schedule_basis, currency_code
                    )
                    VALUES (
                        :a, 'public_skate', 'active', :s, :e,
                        '19:15', '20:00', :d, 'live', 'BYN'
                    )
                    RETURNING id
                    """
                ),
                {"a": arena_id, "s": start, "e": end, "d": start.date()},
            )
        ).scalar_one()
    )
    await db_session.execute(
        text("INSERT INTO ice_session_goings (client_id, ice_session_id) VALUES (:c, :s)"),
        {"c": client_id, "s": future_sid},
    )
    await db_session.commit()
    assert await due_rows(db_session, now=now, limit=20) == []
