"""Цикл: после сеанса спросить тех, кто жал «Я иду»."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from aiogram import Bot

from src.application.ice_going_ask import send_due
from src.infrastructure.db import async_session_factory

logger = logging.getLogger(__name__)


async def run_ice_going_ask_loop(bot: Bot, *, interval_sec: float = 30) -> None:
    while True:
        try:
            async with async_session_factory() as session:
                n = await send_due(session, bot, now=datetime.now(timezone.utc))
            if n:
                logger.info("ice_going_ask sent %s", n)
        except Exception:
            logger.exception("ice_going_ask tick failed")
        await asyncio.sleep(interval_sec)
