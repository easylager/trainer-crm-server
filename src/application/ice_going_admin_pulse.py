"""Admin «Сейчас»: сводка RSVP «Я иду» на сеансах катка."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

_MINSK = ZoneInfo("Europe/Minsk")
_HORIZON_DAYS = 14
_TOP_SESSIONS = 20
_TOP_ARENAS = 10
_RECENT_MARKINGS = 25

_EMPTY_PULSE: dict[str, Any] = {
    "metric": "ice_going_pulse",
    "horizon_days": _HORIZON_DAYS,
    "summary": {
        "markings": 0,
        "distinct_clients": 0,
        "sessions_with_going": 0,
        "arenas_with_going": 0,
        "markings_7d": 0,
        "distinct_clients_7d": 0,
        "markings_prev_7d": 0,
        "distinct_clients_prev_7d": 0,
    },
    "top_sessions": [],
    "top_arenas": [],
    "recent_markings": [],
    "disclaimer": "Снятие «Не иду» удаляет строку; воронку снятий не видим.",
}


def _empty_pulse(as_of_dt: datetime) -> dict[str, Any]:
    out = dict(_EMPTY_PULSE)
    out["as_of"] = as_of_dt.astimezone(_MINSK).isoformat()
    return out


_CLIENT_LABEL = """
COALESCE(
    NULLIF(TRIM(CONCAT_WS(' ', c.first_name, c.last_name)), ''),
    CASE WHEN c.telegram_username IS NOT NULL AND TRIM(c.telegram_username) <> ''
         THEN '@' || TRIM(BOTH '@' FROM c.telegram_username) END,
    'Клиент #' || c.id::text
)
"""


async def get_ice_going_pulse(
    session: AsyncSession,
    *,
    as_of: datetime | None = None,
) -> dict[str, Any]:
    """Агрегаты по ice_session_goings для админского блока «Я иду · лёд»."""
    as_of_dt = as_of or datetime.now(timezone.utc)
    if as_of_dt.tzinfo is None:
        as_of_dt = as_of_dt.replace(tzinfo=timezone.utc)

    has_goings = await session.scalar(text("SELECT to_regclass('public.ice_session_goings')"))
    if not has_goings:
        return _empty_pulse(as_of_dt)

    try:
        async with session.begin_nested():
            return await _ice_going_pulse_loaded(session, as_of_dt=as_of_dt)
    except Exception:
        logger.warning("ice_going_pulse query failed", exc_info=True)
        return _empty_pulse(as_of_dt)


async def _ice_going_pulse_loaded(session: AsyncSession, *, as_of_dt: datetime) -> dict[str, Any]:
    horizon_end = as_of_dt + timedelta(days=_HORIZON_DAYS)
    active_filter = """
        s.status = 'active'
        AND s.starts_at_utc > :as_of
        AND s.starts_at_utc < :horizon_end
    """
    active_params = {"as_of": as_of_dt, "horizon_end": horizon_end}

    summary_row = (
        await session.execute(
            text(
                f"""
                SELECT
                    COUNT(*)::int AS markings,
                    COUNT(DISTINCT g.client_id)::int AS distinct_clients,
                    COUNT(DISTINCT g.ice_session_id)::int AS sessions_with_going,
                    COUNT(DISTINCT s.arena_id)::int AS arenas_with_going
                FROM ice_session_goings g
                JOIN ice_sessions s ON s.id = g.ice_session_id
                WHERE {active_filter}
                """
            ),
            active_params,
        )
    ).mappings().first() or {}

    week_ago = as_of_dt - timedelta(days=7)
    two_weeks_ago = as_of_dt - timedelta(days=14)
    week_row = (
        await session.execute(
            text(
                """
                SELECT
                    COUNT(*) FILTER (WHERE g.created_at >= :week_ago)::int AS markings_7d,
                    COUNT(DISTINCT g.client_id) FILTER (
                        WHERE g.created_at >= :week_ago
                    )::int AS distinct_clients_7d,
                    COUNT(*) FILTER (
                        WHERE g.created_at >= :two_weeks_ago AND g.created_at < :week_ago
                    )::int AS markings_prev_7d,
                    COUNT(DISTINCT g.client_id) FILTER (
                        WHERE g.created_at >= :two_weeks_ago AND g.created_at < :week_ago
                    )::int AS distinct_clients_prev_7d
                FROM ice_session_goings g
                """
            ),
            {"week_ago": week_ago, "two_weeks_ago": two_weeks_ago},
        )
    ).mappings().first() or {}

    top_sessions = [
        dict(row)
        for row in (
            await session.execute(
                text(
                    f"""
                    SELECT
                        s.id AS ice_session_id,
                        s.arena_id,
                        a.name AS arena_name,
                        ci.name AS city_name,
                        s.local_date,
                        to_char(s.starts_at_local, 'HH24:MI') AS starts_at_local,
                        COUNT(*)::int AS going_count
                    FROM ice_session_goings g
                    JOIN ice_sessions s ON s.id = g.ice_session_id
                    JOIN arenas a ON a.id = s.arena_id
                    LEFT JOIN cities ci ON ci.id = a.city_id
                    WHERE {active_filter}
                    GROUP BY s.id, s.arena_id, a.name, ci.name, s.local_date, s.starts_at_local
                    ORDER BY going_count DESC, s.starts_at_utc ASC
                    LIMIT :lim
                    """
                ),
                {**active_params, "lim": _TOP_SESSIONS},
            )
        ).mappings()
    ]
    for row in top_sessions:
        ld = row.get("local_date")
        if hasattr(ld, "isoformat"):
            row["local_date"] = ld.isoformat()

    top_arenas = [
        dict(row)
        for row in (
            await session.execute(
                text(
                    f"""
                    SELECT
                        s.arena_id,
                        a.name AS arena_name,
                        ci.name AS city_name,
                        COUNT(*)::int AS going_count,
                        COUNT(DISTINCT g.ice_session_id)::int AS sessions_with_going
                    FROM ice_session_goings g
                    JOIN ice_sessions s ON s.id = g.ice_session_id
                    JOIN arenas a ON a.id = s.arena_id
                    LEFT JOIN cities ci ON ci.id = a.city_id
                    WHERE {active_filter}
                    GROUP BY s.arena_id, a.name, ci.name
                    ORDER BY going_count DESC, a.name ASC
                    LIMIT :lim
                    """
                ),
                {**active_params, "lim": _TOP_ARENAS},
            )
        ).mappings()
    ]

    recent = [
        dict(row)
        for row in (
            await session.execute(
                text(
                    f"""
                    SELECT
                        g.client_id,
                        {_CLIENT_LABEL} AS client_label,
                        c.telegram_id,
                        g.ice_session_id,
                        a.name AS arena_name,
                        ci.name AS city_name,
                        s.local_date,
                        to_char(s.starts_at_local, 'HH24:MI') AS starts_at_local,
                        s.starts_at_utc,
                        g.created_at
                    FROM ice_session_goings g
                    JOIN clients c ON c.id = g.client_id
                    JOIN ice_sessions s ON s.id = g.ice_session_id
                    JOIN arenas a ON a.id = s.arena_id
                    LEFT JOIN cities ci ON ci.id = a.city_id
                    ORDER BY g.created_at DESC
                    LIMIT :lim
                    """
                ),
                {"lim": _RECENT_MARKINGS},
            )
        ).mappings()
    ]
    for row in recent:
        for key in ("local_date", "starts_at_utc", "created_at"):
            val = row.get(key)
            if hasattr(val, "isoformat"):
                row[key] = val.isoformat()

    as_of_minsk = as_of_dt.astimezone(_MINSK).isoformat()
    return {
        "metric": "ice_going_pulse",
        "as_of": as_of_minsk,
        "horizon_days": _HORIZON_DAYS,
        "summary": {
            "markings": int(summary_row.get("markings") or 0),
            "distinct_clients": int(summary_row.get("distinct_clients") or 0),
            "sessions_with_going": int(summary_row.get("sessions_with_going") or 0),
            "arenas_with_going": int(summary_row.get("arenas_with_going") or 0),
            "markings_7d": int(week_row.get("markings_7d") or 0),
            "distinct_clients_7d": int(week_row.get("distinct_clients_7d") or 0),
            "markings_prev_7d": int(week_row.get("markings_prev_7d") or 0),
            "distinct_clients_prev_7d": int(week_row.get("distinct_clients_prev_7d") or 0),
        },
        "top_sessions": top_sessions,
        "top_arenas": top_arenas,
        "recent_markings": recent,
        "disclaimer": "Снятие «Не иду» удаляет строку; воронку снятий не видим.",
    }
