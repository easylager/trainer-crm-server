"""Публичный билет «Я иду»: записать токен вкладки и спросить статус именно его.

Токен и ключ вкладки приходят кукой и заголовком, не адресом запроса.
Ответ статуса — только ``pending`` / ``confirmed`` / ``expired`` / ``absent`` и действие.
Имени, telegram id и числа людей здесь нет.
"""

from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.deps import get_session
from src.application.catalog_consumer_events import is_prefetch_navigation_request
from src.application.ice_going_ticket import (
    GoingTicketLimitError,
    mint_going_ticket,
    ticket_status_by_token,
    valid_claim_key,
)
from src.application.place_links import going_start_param, ungoing_start_param

router = APIRouter(prefix="/api/public", tags=["public-ice"])
_NO_STORE = {"Cache-Control": "no-store"}
GOING_TOKEN_COOKIE = "glide_going_token"
GOING_KEY_COOKIE = "glide_going_key"


def _prefetch(request: Request) -> bool:
    if is_prefetch_navigation_request(request):
        return True
    for header in ("x-purpose", "x-moz"):
        raw = (request.headers.get(header) or "").strip().lower()
        if "prefetch" in raw or "preview" in raw:
            return True
    return False


def _cookie(request: Request, name: str) -> str | None:
    return valid_claim_key(request.cookies.get(name))


@router.get("/going-tickets/open")
async def open_going_ticket(
    request: Request,
    session_id: int = Query(..., gt=0),
    action: str = Query(...),
    session: AsyncSession = Depends(get_session),
) -> Response:
    """Клик «Я иду» / «Передумал»: токен из куки уходит в ``/start`` и редирект в чат бота.

    Без куки с токеном ведём в бота по старой ссылке ``go_<сеанс>`` и билет не создаём.
    Предзагрузка билет не создаёт. Ключ вкладки ограничивает число новых билетов.
    """
    if _prefetch(request):
        return Response(status_code=204, headers=_NO_STORE)
    if action not in ("go", "ungo"):
        raise HTTPException(status_code=400, detail="bad action")
    token = _cookie(request, GOING_TOKEN_COOKIE)
    claim = _cookie(request, GOING_KEY_COOKIE)
    minted: str | None = None
    if token is not None and claim is not None:
        try:
            minted = await mint_going_ticket(
                session, ice_session_id=int(session_id), action=action, claim_key=claim, token=token
            )
        except GoingTicketLimitError:
            raise HTTPException(status_code=429, detail="too many tickets") from None
        if minted is None:
            raise HTTPException(status_code=404, detail="session not found")
    arena_id = (
        await session.execute(text("SELECT arena_id FROM ice_sessions WHERE id = :sid"), {"sid": int(session_id)})
    ).scalar()
    if arena_id is None:
        raise HTTPException(status_code=404, detail="session not found")
    param = (
        going_start_param(int(session_id), minted)
        if action == "go"
        else ungoing_start_param(int(session_id), minted)
    )
    query = urlencode(
        {
            "startapp": param,
            "surface": "place_page",
            "arena_id": str(int(arena_id or 0)),
            "s": str(int(session_id)),
        }
    )
    return RedirectResponse(
        url=f"/api/public/catalog/open-telegram?{query}",
        status_code=302,
        headers=_NO_STORE,
    )


def _header_token(request: Request, name: str) -> str | None:
    return valid_claim_key(request.headers.get(name))


@router.get("/going-tickets/status")
async def going_ticket_status(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict[str, object]:
    """Статус конкретных билетов. Последний билет ключа вкладки сюда не подмешивается."""
    go_token = _header_token(request, "x-going-go")
    ungo_token = _header_token(request, "x-going-ungo")
    if go_token or ungo_token:
        return {
            "go": await ticket_status_by_token(session, go_token) if go_token else {"status": "absent"},
            "ungo": await ticket_status_by_token(session, ungo_token) if ungo_token else {"status": "absent"},
        }
    single = _header_token(request, "x-going-token")
    if single:
        return await ticket_status_by_token(session, single)
    raise HTTPException(status_code=400, detail="ticket")
