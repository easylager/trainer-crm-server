"""Mini App: конкурс Glide x JUSTSKATE.BY."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.client_bootstrap import ensure_acting_client_id
from src.api.deps import get_session
from src.api.miniapp_auth import (
    MiniAppPrincipal,
    client_catalog_telegram_key,
    get_client_miniapp_principal,
    get_optional_client_miniapp_principal,
)
from src.api.miniapp_auth.deps import MiniappCredentialIn, require_miniapp_credential_in
from src.api.routes.webapp_client_trainer_edges import _parse_profile_id_header
from src.application.giveaway import (
    GiveawayError,
    get_giveaway_state,
    idea_post_allowed,
    nick_post_allowed,
    register_instagram,
    submit_idea,
)

router = APIRouter(tags=["webapp"])


class GiveawayNickBody(BaseModel):
    instagram: str = Field(..., min_length=0, max_length=200)
    ref: int | str | None = None


class GiveawayIdeaBody(BaseModel):
    idea: str


def _http(exc: GiveawayError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=str(exc))


@router.get("/client/giveaway")
async def get_client_giveaway(
    x_profile_id: str | None = Header(None),
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
    cred: MiniappCredentialIn = Depends(require_miniapp_credential_in),
):
    client_id = await ensure_acting_client_id(
        session, principal, cred.raw, _parse_profile_id_header(x_profile_id)
    )
    return await get_giveaway_state(
        session,
        client_id=client_id,
        telegram_id=int(client_catalog_telegram_key(principal)),
    )


@router.post("/client/giveaway/instagram")
async def post_client_giveaway_instagram(
    body: GiveawayNickBody,
    x_profile_id: str | None = Header(None),
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
    cred: MiniappCredentialIn = Depends(require_miniapp_credential_in),
):
    client_id = await ensure_acting_client_id(
        session, principal, cred.raw, _parse_profile_id_header(x_profile_id)
    )
    telegram_id = int(client_catalog_telegram_key(principal))
    if not nick_post_allowed(telegram_id):
        raise HTTPException(status_code=429, detail="Слишком много попыток, подожди минуту")
    try:
        return await register_instagram(
            session,
            client_id=client_id,
            telegram_id=telegram_id,
            raw_nick=body.instagram,
            ref=body.ref,
        )
    except GiveawayError as exc:
        raise _http(exc) from exc


@router.post("/client/giveaway/idea")
async def post_client_giveaway_idea(
    body: GiveawayIdeaBody,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal = Depends(get_client_miniapp_principal),
):
    telegram_id = int(client_catalog_telegram_key(principal))
    if not idea_post_allowed(telegram_id):
        raise HTTPException(status_code=429, detail="Слишком много попыток, подожди минуту")
    try:
        return await submit_idea(session, telegram_id=telegram_id, raw_idea=body.idea)
    except GiveawayError as exc:
        raise _http(exc) from exc


@router.get("/client/giveaway/banner")
async def get_client_giveaway_banner(
    response: Response,
    session: AsyncSession = Depends(get_session),
    principal: MiniAppPrincipal | None = Depends(get_optional_client_miniapp_principal),
):
    """Показывать ли баннер розыгрыша на главной Mini App.

    Без валидного initData ответ прежний, только с joined=false и tickets_count=null.
    С валидным initData добавляется, участвует ли человек и сколько у него билетов.
    Ошибка авторизации или БД не даёт 401/500: баннер просто выглядит как для нового человека.
    """
    from src.application.giveaway_miniapp_banner import (
        miniapp_giveaway_banner_participation,
        miniapp_giveaway_banner_state,
    )

    response.headers["Cache-Control"] = "no-store"
    state = dict(miniapp_giveaway_banner_state())
    state.update({"joined": False, "tickets_count": None})
    if principal is None or not state.get("visible"):
        return state
    try:
        state.update(
            await miniapp_giveaway_banner_participation(
                session, telegram_id=int(client_catalog_telegram_key(principal))
            )
        )
    except Exception:
        pass
    return state
