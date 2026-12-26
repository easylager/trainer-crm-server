"""Уведомления участникам розыгрыша после действий админа."""

import logging

from src.bot import messages as msg


async def notify_idea_rejected(*, telegram_id: int, can_retry: bool) -> bool:
    from src.application.trainer_relay_delivery import send_client_plain_notification

    message = msg.CLIENT_GIVEAWAY_IDEA_REJECTED
    if can_retry:
        message += " " + msg.CLIENT_GIVEAWAY_IDEA_RETRY
    try:
        await send_client_plain_notification(telegram_chat_id=telegram_id, html_text=message)
    except Exception:
        logging.getLogger(__name__).exception("giveaway idea notification failed")
        return False
    return True
