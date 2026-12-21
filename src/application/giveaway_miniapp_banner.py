"""Баннер «Розыгрыш коньков» в Mini App: ответ для отдельного скрипта баннера.

Скрипт giveaway-miniapp-banner.js спрашивает этот ответ уже после загрузки экрана.
Баннера нет, когда выключен GIVEAWAY_BANNER_ENABLED, до старта конкурса
(GIVEAWAY_STARTS_AT) и после его конца (GIVEAWAY_ENDS_AT).
"""

from __future__ import annotations

from datetime import datetime, timezone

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
