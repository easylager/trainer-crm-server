"""Admin pulse for ice session «Я иду»."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.ice_going_admin_pulse import get_ice_going_pulse
from src.application.stats_use_cases import get_platform_stats


async def _seed_going(db_session: AsyncSession) -> tuple[int, int, int]:
    city_id = int(
        (
            await db_session.execute(
                text(
                    """
                    INSERT INTO cities (name, country, price_group, is_active, sort_order)
                    VALUES ('Pulse City', 'BY', 'default', true, 0)
                    RETURNING id
                    """
                )
            )
        ).scalar_one()
    )
    arena_id = int(
        (
            await db_session.execute(
                text(
                    """
                    INSERT INTO arenas (city_id, name, latitude, longitude, is_active, is_confirmed, venue_type)
                    VALUES (:cid, 'Pulse Rink', 53.9, 27.5, true, true, 'ice')
                    RETURNING id
                    """
                ),
                {"cid": city_id},
            )
        ).scalar_one()
    )
    start = datetime.now(timezone.utc) + timedelta(days=2)
    end = start + timedelta(minutes=45)
    sid = int(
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
                        '21:00', '21:45', :d, 'live', 'BYN'
                    )
                    RETURNING id
                    """
                ),
                {"a": arena_id, "s": start, "e": end, "d": start.date()},
            )
        ).scalar_one()
    )
    client_id = int(
        (
            await db_session.execute(
                text(
                    """
                    INSERT INTO clients (first_name, telegram_username, telegram_id, is_sandbox)
                    VALUES ('Анна', 'anna_go', 991122, false)
                    RETURNING id
                    """
                )
            )
        ).scalar_one()
    )
    await db_session.execute(
        text(
            """
            INSERT INTO ice_session_goings (client_id, ice_session_id)
            VALUES (:c, :s)
            """
        ),
        {"c": client_id, "s": sid},
    )
    await db_session.commit()
    return arena_id, sid, client_id


@pytest.mark.asyncio
async def test_pulse_empty_when_goings_table_missing() -> None:
    session = AsyncMock()

    async def scalar(stmt, *args, **kwargs):
        sql = str(stmt)
        if "ice_session_goings" in sql and "to_regclass" in sql:
            return None
        return None

    session.scalar = scalar
    out = await get_ice_going_pulse(session, as_of=datetime(2026, 12, 7, tzinfo=timezone.utc))
    assert out["summary"]["markings"] == 0
    assert out["top_sessions"] == []


@pytest.mark.asyncio
async def test_get_ice_going_pulse_counts_marking(db_session: AsyncSession) -> None:
    before = await get_ice_going_pulse(db_session)
    arena_id, sid, client_id = await _seed_going(db_session)
    data = await get_ice_going_pulse(db_session)
    assert data["metric"] == "ice_going_pulse"
    assert data["summary"]["markings"] == before["summary"]["markings"] + 1
    assert data["summary"]["distinct_clients"] == before["summary"]["distinct_clients"] + 1
    assert data["summary"]["sessions_with_going"] == before["summary"]["sessions_with_going"] + 1
    assert data["summary"]["arenas_with_going"] == before["summary"]["arenas_with_going"] + 1
    assert data["summary"]["markings_7d"] >= before["summary"]["markings_7d"] + 1
    top = next(t for t in data["top_sessions"] if t["ice_session_id"] == sid)
    assert top["arena_id"] == arena_id
    assert top["going_count"] >= 1
    recent_ids = {r["client_id"] for r in data["recent_markings"]}
    assert client_id in recent_ids
    anna = next(r for r in data["recent_markings"] if r["client_id"] == client_id)
    assert anna["client_label"] == "Анна"
    assert anna["ice_session_id"] == sid


@pytest.mark.asyncio
async def test_platform_stats_includes_ice_going_pulse(db_session: AsyncSession) -> None:
    stats = await get_platform_stats(db_session)
    pulse = stats["ice_going_pulse"]
    assert pulse["metric"] == "ice_going_pulse"
    assert "summary" in pulse
    assert "top_sessions" in pulse
