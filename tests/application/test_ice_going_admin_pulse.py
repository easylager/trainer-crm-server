"""Админский срез «Я иду» не роняет транзакцию."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest

from src.application.ice_going_admin_pulse import get_ice_going_pulse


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
