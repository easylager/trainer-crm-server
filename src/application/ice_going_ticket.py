"""Билет «Я иду» без личности: токен в ``/start``, страница спрашивает статус этого токена.

В строке нет telegram id и нет client id. Подтверждённый токен второй раз ничего не отмечает
и срок жизни не сдвигает. Протухший токен ничего не подтверждает.
"""

from __future__ import annotations

import re
import secrets
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_CLAIM_RE = re.compile(r"^[A-Za-z0-9_-]{16,43}$")


def new_ticket_token() -> str:
    return secrets.token_urlsafe(16)


def valid_claim_key(value: str | None) -> str | None:
    key = (value or "").strip()
    if not _CLAIM_RE.match(key):
        return None
    return key


# Сколько новых билетов один ключ вкладки может создать за полчаса. Повтор того же токена не считается.
GOING_TICKETS_PER_KEY = 8


class GoingTicketLimitError(Exception):
    """У ключа вкладки уже слишком много новых билетов."""


async def recent_ticket_count(session: AsyncSession, claim_key: str) -> int:
    key = valid_claim_key(claim_key)
    if key is None:
        return 0
    count = (
        await session.execute(
            text(
                """
                SELECT COUNT(*)
                FROM ice_going_tickets
                WHERE claim_key = :key
                  AND created_at > NOW() - INTERVAL '30 minutes'
                """
            ),
            {"key": key},
        )
    ).scalar()
    return int(count or 0)


async def mint_going_ticket(
    session: AsyncSession,
    *,
    ice_session_id: int,
    action: str,
    claim_key: str,
    token: str,
) -> str | None:
    """Записать уже выбранный токен. ``None`` — сеанса нет или этот токен уже потрачен.

    Повтор того же неподтверждённого токена возвращает его же и не занимает новый лимит.
    """
    if action not in ("go", "ungo"):
        return None
    key = valid_claim_key(claim_key)
    ticket = valid_claim_key(token)
    if key is None or ticket is None:
        return None
    live = (
        await session.execute(
            text(
                """
                SELECT 1
                FROM ice_sessions s
                JOIN arenas a ON a.id = s.arena_id
                WHERE s.id = :sid
                  AND s.status = 'active'
                  AND a.is_active IS TRUE
                """
            ),
            {"sid": int(ice_session_id)},
        )
    ).first()
    if live is None:
        return None
    await session.execute(text("DELETE FROM ice_going_tickets WHERE expires_at < NOW() - INTERVAL '1 day'"))
    existing = (
        await session.execute(
            text(
                """
                SELECT ice_session_id, action, claim_key,
                       confirmed_at IS NOT NULL AS confirmed,
                       expires_at <= NOW() AS expired
                FROM ice_going_tickets
                WHERE token = :token
                """
            ),
            {"token": ticket},
        )
    ).mappings().first()
    if existing is not None:
        same = (
            int(existing["ice_session_id"]) == int(ice_session_id)
            and str(existing["action"]) == action
            and str(existing["claim_key"]) == key
            and not existing["confirmed"]
            and not existing["expired"]
        )
        return ticket if same else None
    if await recent_ticket_count(session, key) >= GOING_TICKETS_PER_KEY:
        raise GoingTicketLimitError
    await session.execute(
        text(
            """
            INSERT INTO ice_going_tickets (token, ice_session_id, action, claim_key, expires_at)
            VALUES (:token, :sid, :action, :key, NOW() + INTERVAL '30 minutes')
            """
        ),
        {"token": ticket, "sid": int(ice_session_id), "action": action, "key": key},
    )
    await session.commit()
    return ticket


def _status_of(row: Any) -> dict[str, str]:
    if row is None:
        return {"status": "absent"}
    if row["expired"]:
        return {"action": str(row["action"]), "status": "expired"}
    return {
        "action": str(row["action"]),
        "status": "confirmed" if row["confirmed"] else "pending",
    }


_TICKET_SQL = """
    SELECT action,
           confirmed_at IS NOT NULL AS confirmed,
           expires_at <= NOW() AS expired
    FROM ice_going_tickets
"""


async def ticket_status_by_token(session: AsyncSession, token: str) -> dict[str, str]:
    key = valid_claim_key(token)
    if key is None:
        return {"status": "absent"}
    row = (
        await session.execute(text(_TICKET_SQL + " WHERE token = :token"), {"token": key})
    ).mappings().first()
    return _status_of(row)


async def ticket_is_open(
    session: AsyncSession,
    *,
    token: str,
    ice_session_id: int,
    action: str,
) -> bool:
    """Токен ещё можно подтвердить один раз: тот сеанс, то действие, срок не вышел, подтверждения нет."""
    row = (
        await session.execute(
            text(
                """
                SELECT 1
                FROM ice_going_tickets
                WHERE token = :token
                  AND ice_session_id = :sid
                  AND action = :action
                  AND confirmed_at IS NULL
                  AND expires_at > NOW()
                """
            ),
            {"token": token, "sid": int(ice_session_id), "action": action},
        )
    ).first()
    return row is not None


async def confirm_going_ticket(
    session: AsyncSession,
    *,
    token: str,
    ice_session_id: int,
    action: str,
) -> bool:
    """Забрать токен один раз. ``False`` — его уже подтвердили или срок вышел.

    ``UPDATE … WHERE confirmed_at IS NULL RETURNING`` держит строку до commit,
    поэтому вторая параллельная отметка по той же ссылке не проходит.
    Сам commit делает вызывающий код вместе с отметкой.
    """
    row = (
        await session.execute(
            text(
                """
                UPDATE ice_going_tickets
                SET confirmed_at = NOW()
                WHERE token = :token
                  AND ice_session_id = :sid
                  AND action = :action
                  AND confirmed_at IS NULL
                  AND expires_at > NOW()
                RETURNING token
                """
            ),
            {"token": token, "sid": int(ice_session_id), "action": action},
        )
    ).first()
    return row is not None
