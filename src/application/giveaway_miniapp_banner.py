"""Баннер «Розыгрыш коньков» в Mini App: ответ для отдельного скрипта баннера.

Скрипт giveaway-miniapp-banner.js спрашивает этот ответ уже после загрузки экрана.
Баннера нет, когда выключен GIVEAWAY_BANNER_ENABLED, до старта конкурса
(GIVEAWAY_STARTS_AT) и после его конца (GIVEAWAY_ENDS_AT).
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from src.shared.config import Settings


def miniapp_giveaway_banner_state(
    *,
    now: datetime | None = None,
    settings: Settings | None = None,
) -> dict:
    """{"visible": bool, "ends_at": iso | None}. Любая ошибка настроек значит «не показывать»."""
    from src.application.giveaway import contest_window

    hidden = {"visible": False, "ends_at": None}
    try:
        cfg = settings or Settings()
        if not bool(getattr(cfg, "giveaway_banner_enabled", True)):
            return hidden
        starts, ends = contest_window(cfg)
    except Exception:
        return hidden
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    if current < starts or current > ends:
        return hidden
    return {"visible": True, "ends_at": ends.isoformat()}


async def miniapp_giveaway_banner_participation(
    session: AsyncSession,
    *,
    telegram_id: int,
    now: datetime | None = None,
) -> dict:
    """{"joined": bool, "tickets_count": int | None} для подписи баннера.

    Только чтение: билеты считаются так же, как на экране розыгрыша, но без записи
    зачёта «Кто кого» (экран розыгрыша засчитает его сам при открытии).
    Любая ошибка значит «не участвует», баннер от этого не ломается.
    """
    from src.application import giveaway as gw

    unknown = {"joined": False, "tickets_count": None}
    try:
        current = gw._aware(now)
        entry = await gw._entry_by_telegram(session, int(telegram_id))
        if entry is None or entry.get("disqualified_at") is not None:
            return unknown
        starts, ends = gw.contest_window()
        tid = int(telegram_id)
        rink = await gw._has_rink_subscription(session, tid, ends)
        going = await gw._has_going_mark(session, int(entry["client_id"]), tid, ends)
        kk = entry.get("kk_credited_at") is not None
        if not kk and gw.contest_phase(current) != "upcoming":
            kk = await gw._has_completed_kk_game(session, tid, starts, ends)
        referrals = await gw._referral_count(session, tid)
        tickets = gw.chances_for(
            registered=True,
            rink_subscribed=rink,
            going_done=going,
            kk=kk,
            story=bool(entry.get("story_confirmed_at")),
            idea=entry["idea"],
            referrals=referrals,
        )
        return {"joined": True, "tickets_count": int(tickets)}
    except Exception:
        try:
            await session.rollback()
        except Exception:
            pass
        return unknown
