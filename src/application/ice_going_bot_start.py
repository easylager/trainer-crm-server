"""«Я иду» с сайта: ``/start go_<ice_session_id>``.

У страницы катка нет Mini App initData, поэтому кнопка ведёт в чат бота — так же,
как «сообщать о новом расписании». Бот заводит клиента и ставит отметку на сеанс.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.client_session_use_cases import get_or_create_session
from src.application.client_use_cases import get_or_create_client
from src.application.ice_going_ticket import confirm_going_ticket
from src.application.ice_session_going import IceGoingError, set_going
from src.application.place_links import parse_going_launch, parse_going_start_param, parse_ungoing_start_param


def parse_going_start(payload: str | None) -> int | None:
    return parse_going_start_param(payload)


def parse_ungoing_start(payload: str | None) -> int | None:
    return parse_ungoing_start_param(payload)


def parse_going_bot_start(payload: str | None) -> tuple[int, str | None, bool] | None:
    return parse_going_launch(payload)


async def mark_going_from_bot_start(
    session: AsyncSession,
    *,
    telegram_id: int,
    ice_session_id: int,
    webapp_base_url: str,
    telegram_username: str | None = None,
    going: bool = True,
    ticket_token: str | None = None,
) -> dict[str, Any] | None:
    """Создать клиента и отметить сеанс. ``None`` — некого заводить.

    Ответ: ``{"text", "button_text", "url"}``. ``url`` — ``None``, если Mini App
    недоступен или сеанс уже не найти.
    """
    if int(telegram_id) <= 0:
        return None
    client_id = await get_or_create_client(session, int(telegram_id), telegram_username=telegram_username)
    await session.commit()
    await get_or_create_session(int(telegram_id), session)
    row = (
        await session.execute(
            text(
                """
                SELECT s.arena_id
                FROM ice_sessions s
                JOIN arenas a ON a.id = s.arena_id
                WHERE s.id = :sid
                  AND s.status = 'active'
                  AND a.is_active IS TRUE
                """
            ),
            {"sid": int(ice_session_id)},
        )
    ).mappings().first()
    base = (webapp_base_url or "").strip().rstrip("/")
    if row is None:
        return {
            "text": (
                "Этого сеанса уже нет в расписании. "
                "На странице катка можно отметить тот, который ещё впереди."
            ),
            "button_text": "",
            "url": None,
        }
    arena_id = int(row["arena_id"])
    url = (
        f"{base}/webapp/arena?arena_id={arena_id}&s={int(ice_session_id)}&share=invite"
        if base.lower().startswith("https://")
        else None
    )
    action = "go" if going else "ungo"
    if ticket_token:
        claimed = await confirm_going_ticket(
            session, token=ticket_token, ice_session_id=int(ice_session_id), action=action
        )
        if not claimed:
            return {
                "text": "Ссылка уже не действует. На странице катка нажми кнопку ещё раз.",
                "button_text": "Открыть каток",
                "url": url,
            }
    try:
        await set_going(
            session, client_id=int(client_id), ice_session_id=int(ice_session_id), going=bool(going)
        )
    except IceGoingError as exc:
        await session.rollback()
        return {"text": str(exc), "button_text": "Открыть каток", "url": url}
    if not going:
        return {"text": "Снял отметку.", "button_text": "", "url": None}
    return {
        "text": "Отметка есть, спасибо!\n\nТак видно, где лёд живой. Можно сразу позвать своих.",
        "button_text": "Позвать своих",
        "url": url,
    }


async def unmark_going_from_bot_start(
    session: AsyncSession,
    *,
    telegram_id: int,
    ice_session_id: int,
    webapp_base_url: str,
    telegram_username: str | None = None,
    ticket_token: str | None = None,
) -> dict[str, Any] | None:
    """Снять отметку по ``/start ungo_<сеанс>``. Тот же клиент, что ставил «Я иду»."""
    return await mark_going_from_bot_start(
        session,
        telegram_id=telegram_id,
        ice_session_id=ice_session_id,
        webapp_base_url=webapp_base_url,
        telegram_username=telegram_username,
        going=False,
        ticket_token=ticket_token,
    )
