"""Админка розыгрыша коньков: участники, сторис, бан, CSV. Новый модуль, webapp.py не растим."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.deps import get_session
from src.api.miniapp_auth.deps import get_admin_miniapp_principal
from src.api.miniapp_auth.types import MiniAppPrincipal
from src.application.giveaway import (
    GiveawayError,
    admin_entry,
    admin_entry_instagram,
    admin_list_entries,
    confirm_story,
    disqualify_entry,
    export_tickets,
    reject_idea,
    restore_entry,
    unconfirm_story,
)
from src.bot import messages as msg
from src.bot.giveaway_notifications import notify_idea_rejected

router = APIRouter(tags=["webapp-admin-giveaway"])
logger = logging.getLogger(__name__)

_PREFIX = "/admin/giveaway"


def _http(exc: GiveawayError):
    from fastapi import HTTPException

    return HTTPException(status_code=exc.status, detail=str(exc))


@router.get(_PREFIX)
async def get_admin_giveaway(
    response: Response,
    q: str | None = Query(None, max_length=200),
    status: str = Query("all"),
    principal: MiniAppPrincipal = Depends(get_admin_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    del principal
    response.headers["Cache-Control"] = "no-store"
    try:
        return await admin_list_entries(session, query=q, status=status)
    except GiveawayError as exc:
        raise _http(exc) from exc


@router.get(_PREFIX + "/export.csv")
async def get_admin_giveaway_csv(
    principal: MiniAppPrincipal = Depends(get_admin_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    del principal
    report = await export_tickets(session)
    body = "\ufeff" + report["csv"]
    return Response(
        content=body.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="glide-giveaway.csv"',
            "Cache-Control": "no-store",
        },
    )


async def _after_action(session: AsyncSession, entry_id: int, extra: dict) -> dict:
    return {"item": await admin_entry(session, entry_id), **extra}


@router.post(_PREFIX + "/{entry_id:int}/ideas/{idea_id:int}/reject")
async def post_admin_giveaway_reject_idea(
    entry_id: int,
    idea_id: int,
    principal: MiniAppPrincipal = Depends(get_admin_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    try:
        result = await reject_idea(
            session, entry_id=entry_id, idea_id=idea_id, admin_telegram_id=int(principal.user_id)
        )
    except GiveawayError as exc:
        raise _http(exc) from exc
    notified = await notify_idea_rejected(**result)
    return await _after_action(session, entry_id, {"notified": notified})


@router.post(_PREFIX + "/{entry_id:int}/story")
async def post_admin_giveaway_story(
    entry_id: int,
    principal: MiniAppPrincipal = Depends(get_admin_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    from src.application.trainer_relay_delivery import send_client_plain_notification

    try:
        nick = await admin_entry_instagram(session, entry_id)
        result = await confirm_story(session, instagram=nick, admin_telegram_id=int(principal.user_id))
    except GiveawayError as exc:
        raise _http(exc) from exc
    notified = False
    if result.get("notify"):
        try:
            await send_client_plain_notification(
                telegram_chat_id=int(result["telegram_id"]),
                html_text=msg.CLIENT_GIVEAWAY_STORY_OK.format(chances=int(result["chances"])),
            )
            notified = True
        except Exception:
            logger.exception("giveaway story notify failed")
    return await _after_action(
        session,
        entry_id,
        {"already": bool(result.get("already")), "notified": notified},
    )


@router.post(_PREFIX + "/{entry_id:int}/unstory")
async def post_admin_giveaway_unstory(
    entry_id: int,
    principal: MiniAppPrincipal = Depends(get_admin_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    del principal
    try:
        nick = await admin_entry_instagram(session, entry_id)
        await unconfirm_story(session, instagram=nick)
    except GiveawayError as exc:
        raise _http(exc) from exc
    return await _after_action(session, entry_id, {})


@router.post(_PREFIX + "/{entry_id:int}/ban")
async def post_admin_giveaway_ban(
    entry_id: int,
    principal: MiniAppPrincipal = Depends(get_admin_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    del principal
    try:
        nick = await admin_entry_instagram(session, entry_id)
        result = await disqualify_entry(session, instagram=nick)
    except GiveawayError as exc:
        raise _http(exc) from exc
    return await _after_action(session, entry_id, {"already": bool(result.get("already"))})


@router.post(_PREFIX + "/{entry_id:int}/unban")
async def post_admin_giveaway_unban(
    entry_id: int,
    principal: MiniAppPrincipal = Depends(get_admin_miniapp_principal),
    session: AsyncSession = Depends(get_session),
):
    del principal
    try:
        nick = await admin_entry_instagram(session, entry_id)
        result = await restore_entry(session, instagram=nick)
    except GiveawayError as exc:
        raise _http(exc) from exc
    return await _after_action(session, entry_id, {"already": bool(result.get("already"))})
