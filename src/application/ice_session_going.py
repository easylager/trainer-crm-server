"""RSVP «Я иду» на канонический сеанс катка."""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_TOO_LATE = "Этот сеанс уже прошёл"
_NOT_FOUND = "Сеанс не найден"
_CAP = 20
_CAP_HIT = "Слишком много отметок сразу. Сними лишние."


class IceGoingError(ValueError):
    def __init__(self, message: str, *, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


async def going_snapshot(
    session: AsyncSession,
    arena_id: int,
    *,
    client_id: int | None = None,
) -> dict[str, dict[str, Any]]:
    rows = (
        await session.execute(
            text(
                """
                SELECT g.ice_session_id AS sid,
                       COUNT(*)::int AS n,
                       BOOL_OR(g.client_id = :cid) AS me
                FROM ice_session_goings g
                JOIN ice_sessions s ON s.id = g.ice_session_id
                WHERE s.arena_id = :aid
                  AND s.status = 'active'
                  AND s.starts_at_utc > NOW() - INTERVAL '2 hours'
                GROUP BY g.ice_session_id
                """
            ),
            {"aid": int(arena_id), "cid": int(client_id or 0)},
        )
    ).mappings()
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        out[str(int(row["sid"]))] = {
            "count": int(row["n"] or 0),
            "me": bool(row["me"]) if client_id else False,
        }
    return out


async def _session_row(session: AsyncSession, ice_session_id: int) -> dict[str, Any] | None:
    row = (
        await session.execute(
            text(
                """
                SELECT id, arena_id, status, starts_at_utc
                FROM ice_sessions
                WHERE id = :sid
                """
            ),
            {"sid": int(ice_session_id)},
        )
    ).mappings().first()
    return dict(row) if row else None


async def set_going(
    session: AsyncSession,
    *,
    client_id: int,
    ice_session_id: int,
    going: bool,
) -> dict[str, Any]:
    slot = await _session_row(session, ice_session_id)
    if slot is None or str(slot.get("status") or "") != "active":
        raise IceGoingError(_NOT_FOUND, status=404)
    live = (
        await session.execute(
            text("SELECT (:start > NOW() - INTERVAL '2 hours') AS ok"),
            {"start": slot["starts_at_utc"]},
        )
    ).scalar_one()
    if not live:
        raise IceGoingError(_TOO_LATE, status=409)

    if going:
        n_active = int(
            (
                await session.execute(
                    text(
                        """
                        SELECT COUNT(*) FROM ice_session_goings g
                        JOIN ice_sessions s ON s.id = g.ice_session_id
                        WHERE g.client_id = :cid
                          AND s.status = 'active'
                          AND s.starts_at_utc > NOW()
                        """
                    ),
                    {"cid": int(client_id)},
                )
            ).scalar_one()
            or 0
        )
        already = (
            await session.execute(
                text(
                    """
                    SELECT 1 FROM ice_session_goings
                    WHERE client_id = :cid AND ice_session_id = :sid
                    """
                ),
                {"cid": int(client_id), "sid": int(ice_session_id)},
            )
        ).first()
        if already is None and n_active >= _CAP:
            raise IceGoingError(_CAP_HIT, status=409)
        await session.execute(
            text(
                """
                INSERT INTO ice_session_goings (client_id, ice_session_id)
                VALUES (:cid, :sid)
                ON CONFLICT (client_id, ice_session_id) DO NOTHING
                """
            ),
            {"cid": int(client_id), "sid": int(ice_session_id)},
        )
    else:
        await session.execute(
            text(
                """
                DELETE FROM ice_session_goings
                WHERE client_id = :cid AND ice_session_id = :sid
                """
            ),
            {"cid": int(client_id), "sid": int(ice_session_id)},
        )
    await session.commit()
    snap = await going_snapshot(session, int(slot["arena_id"]), client_id=int(client_id))
    one = snap.get(str(int(ice_session_id)), {"count": 0, "me": False})
    return {
        "session_id": int(ice_session_id),
        "arena_id": int(slot["arena_id"]),
        "count": int(one["count"]),
        "me": bool(one["me"]),
        "sessions": snap,
    }
