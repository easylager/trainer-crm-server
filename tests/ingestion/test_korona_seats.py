"""Опрос кассы «Замка» отдельно от страницы ТЦ."""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text

from src.ingestion.korona_seats import (
    DAY_POLL,
    HOT_POLL,
    NIGHT_POLL,
    OpenSession,
    korona_poll_interval,
    plan_seat_writes,
    poll_is_due,
    seats_alert_transition,
    tick_korona_seats,
)
from src.ingestion.koronaticket_rink import KoronaRinkSession

MINSK = ZoneInfo("Europe/Minsk")
_FIXTURES = Path(__file__).resolve().parents[2] / "data/fixtures/minsk-zamok"
_DAY = date(2026, 10, 4)


def _korona(**overrides) -> KoronaRinkSession:
    raw = dict(
        local_date=_DAY,
        starts_at_local="13:15",
        ends_at_local="14:00",
        count=115,
        bought=40,
        locked=5,
        ordered=0,
        remaining=70,
        is_available=True,
    )
    raw.update(overrides)
    return KoronaRinkSession(**raw)


def test_poll_interval_is_faster_before_a_session_and_on_weekends() -> None:
    thursday = datetime(2026, 12, 10, 12, 0, tzinfo=MINSK)
    assert korona_poll_interval(thursday, session_within_2h=False) == DAY_POLL
    assert korona_poll_interval(thursday, session_within_2h=True) == HOT_POLL
    saturday = datetime(2026, 12, 12, 15, 0, tzinfo=MINSK)
    assert korona_poll_interval(saturday, session_within_2h=False) == HOT_POLL
    night = datetime(2026, 12, 10, 2, 0, tzinfo=MINSK)
    assert korona_poll_interval(night, session_within_2h=False) == NIGHT_POLL


def test_poll_is_due_from_the_last_attempt() -> None:
    now = datetime(2026, 12, 10, 12, 0, tzinfo=MINSK)
    assert poll_is_due(None, now, interval=DAY_POLL) is True
    assert poll_is_due(now - timedelta(minutes=4), now, interval=DAY_POLL) is False
    assert poll_is_due(now - timedelta(minutes=5), now, interval=DAY_POLL) is True


def test_plan_closes_a_session_the_register_dropped() -> None:
    writes = plan_seat_writes(
        [
            OpenSession(_DAY, "13:15", "96 мест"),
            OpenSession(_DAY, "12:00", "10 мест"),
            OpenSession(date(2026, 10, 20), "13:15", "50 мест"),
            OpenSession(_DAY, "16:00", None),
        ],
        [_korona(is_available=False)],
    )
    by_start = {item.starts_at_local: item.capacity_note for item in writes}
    assert by_start["13:15"] == "продажа закрыта"
    assert by_start["12:00"] == "продажа закрыта"
    assert "16:00" not in by_start
    assert all(item.local_date != date(2026, 10, 20) for item in writes)
    assert plan_seat_writes([OpenSession(_DAY, "13:15", "96 мест")], []) == []
    open_note = plan_seat_writes([OpenSession(_DAY, "13:15", "96 мест")], [_korona()])
    assert open_note[0].capacity_note == "70 мест"


def test_daytime_silence_alerts_once_until_the_register_answers() -> None:
    now = datetime(2026, 12, 10, 12, 0, tzinfo=MINSK)
    old = now - timedelta(minutes=31)
    assert seats_alert_transition(last_ok=old, outage_since=None, now=now, state=None) == "stale"
    assert seats_alert_transition(last_ok=old, outage_since=None, now=now, state="stale") is None
    assert seats_alert_transition(last_ok=now, outage_since=None, now=now, state="stale") == "ok"
    assert seats_alert_transition(last_ok=now, outage_since=None, now=now, state="ok") is None
    # Попытки идут, удачного ответа не было: часы стоят на первой неудаче.
    assert seats_alert_transition(last_ok=None, outage_since=old, now=now, state=None) == "stale"
    assert (
        seats_alert_transition(
            last_ok=None,
            outage_since=now - timedelta(minutes=10),
            now=now,
            state=None,
        )
        is None
    )
    night = datetime(2026, 12, 10, 2, 0, tzinfo=MINSK)
    assert (
        seats_alert_transition(
            last_ok=night - timedelta(hours=3),
            outage_since=None,
            now=night,
            state=None,
        )
        is None
    )
    assert seats_alert_transition(last_ok=None, outage_since=None, now=now, state=None) is None


@pytest.mark.asyncio
async def test_tick_writes_notes_from_fixture_without_the_mall_site(db_session, seed_city_id) -> None:
    await db_session.execute(
        text("UPDATE ice_parser_jobs SET is_enabled = false WHERE parser_key = 'zamok_html_v1'")
    )
    arena_id = int(
        (
            await db_session.execute(
                text(
                    """
                    INSERT INTO arenas (city_id, name, address, is_active, is_confirmed)
                    VALUES (:cid, :name, 'пр-т Победителей, 65', true, true)
                    RETURNING id
                    """
                ),
                {"cid": int(seed_city_id), "name": f"Замок-seats-{uuid.uuid4().hex[:6]}"},
            )
        ).scalar_one()
    )
    await db_session.execute(
        text(
            """
            INSERT INTO ice_parser_jobs (arena_id, parser_key, is_enabled, cadence, next_run_at, config)
            VALUES (:aid, 'zamok_html_v1', true, 'daily', :next_run, CAST(:cfg AS jsonb))
            """
        ),
        {
            "aid": arena_id,
            "next_run": datetime(2026, 10, 4, 8, 0, tzinfo=MINSK),
            "cfg": json.dumps({"fixture_dir": str(_FIXTURES), "timezone": "Europe/Minsk"}),
        },
    )
    now = datetime(2026, 10, 4, 9, 0, tzinfo=MINSK)

    async def _session(day: date, start: str, note: str | None) -> None:
        hour, minute = (int(part) for part in start.split(":"))
        start_at = datetime(day.year, day.month, day.day, hour, minute, tzinfo=MINSK)
        start_local = time(hour, minute)
        end_local = time(14, 0)
        await db_session.execute(
            text(
                """
                INSERT INTO ice_sessions (
                    arena_id, kind, starts_at_utc, ends_at_utc, local_date,
                    starts_at_local, ends_at_local, currency_code, status, source_id, capacity_note
                )
                VALUES (
                    :aid, 'public_skate', :s, :e, :d, :st, :et, 'BYN', 'active', :sid, :note
                )
                """
            ),
            {
                "aid": arena_id,
                "s": start_at,
                "e": start_at + timedelta(minutes=45),
                "d": day,
                "st": start_local,
                "et": end_local,
                "sid": f"seats-{start}",
                "note": note,
            },
        )

    await _session(_DAY, "13:15", "96 мест")
    await _session(_DAY, "12:00", "10 мест")
    await _session(date(2026, 10, 20), "13:15", "50 мест")

    async def _sender(_text: str, *, event: str) -> bool:
        return True

    await tick_korona_seats(db_session, now=now, sender=_sender, proxy_url=None)
    rows = (
        await db_session.execute(
            text(
                """
                SELECT local_date, to_char(starts_at_local, 'HH24:MI'), capacity_note, capacity_checked_at
                FROM ice_sessions
                WHERE arena_id = :aid
                ORDER BY local_date, starts_at_local
                """
            ),
            {"aid": arena_id},
        )
    ).all()
    by_key = {(row[0], row[1]): (row[2], row[3]) for row in rows}
    assert by_key[(_DAY, "13:15")][0] == "продажа закрыта"
    assert by_key[(_DAY, "13:15")][1] is not None
    assert by_key[(_DAY, "12:00")][0] == "продажа закрыта"
    assert by_key[(date(2026, 10, 20), "13:15")] == ("50 мест", None)
    poll = (
        await db_session.execute(
            text("SELECT last_ok_at, last_error FROM ice_ticket_polls WHERE arena_id = :aid"),
            {"aid": arena_id},
        )
    ).one()
    assert poll.last_ok_at is not None
    assert poll.last_error is None


@pytest.mark.asyncio
async def test_requires_by_egress_does_not_fetch_direct(db_session, seed_city_id, monkeypatch) -> None:
    await db_session.execute(
        text("UPDATE ice_parser_jobs SET is_enabled = false WHERE parser_key = 'zamok_html_v1'")
    )
    arena_id = int(
        (
            await db_session.execute(
                text(
                    """
                    INSERT INTO arenas (city_id, name, address, is_active, is_confirmed)
                    VALUES (:cid, :name, 'ул. Ледовая, 1', true, true)
                    RETURNING id
                    """
                ),
                {"cid": int(seed_city_id), "name": f"Замок-egress-{uuid.uuid4().hex[:6]}"},
            )
        ).scalar_one()
    )
    await db_session.execute(
        text(
            """
            INSERT INTO ice_parser_jobs (arena_id, parser_key, is_enabled, cadence, next_run_at, config)
            VALUES (:aid, 'zamok_html_v1', true, 'daily', :next_run, CAST(:cfg AS jsonb))
            """
        ),
        {
            "aid": arena_id,
            "next_run": datetime(2026, 12, 10, 8, 0, tzinfo=MINSK),
            "cfg": json.dumps({"requires_by_egress": True, "timezone": "Europe/Minsk"}),
        },
    )

    async def _boom(_url: str) -> str:
        raise AssertionError("касса ушла напрямую")

    monkeypatch.setattr("src.ingestion.korona_seats.fetch_http_text", _boom)
    now = datetime(2026, 12, 10, 12, 0, tzinfo=MINSK)
    await tick_korona_seats(
        db_session,
        now=now,
        sender=lambda *_a, **_k: _async_true(),
        proxy_url=None,
    )
    row = (
        await db_session.execute(
            text(
                "SELECT last_error, last_ok_at, outage_since FROM ice_ticket_polls WHERE arena_id = :aid"
            ),
            {"aid": arena_id},
        )
    ).one()
    assert row.last_error == "requires_by_egress"
    assert row.last_ok_at is None
    assert row.outage_since is not None


async def _async_true() -> bool:
    return True
