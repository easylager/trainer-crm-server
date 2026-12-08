"""Ответы после сеанса: народ, лёд, по желанию слово."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from aiogram import F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, ForceReply, Message

from src.application.ice_going_ask import (
    LOAD_CALM,
    LOAD_OK,
    LOAD_PACKED,
    MINSK_TZ,
    STATUS_ICE,
    STATUS_LOAD,
    STATUS_MISSED,
    STATUS_NOTE,
    answer_load,
    answer_score,
    answer_went,
    ice_keyboard,
    ice_text,
    load_keyboard,
    load_text,
    missed_text,
    note_keyboard,
    note_prompt_text,
    note_rejected_text,
    note_saved_text,
    load_ask_for_telegram,
    parse_callback,
    mark_note_prompt,
    save_note,
    score_thanks_text,
    when_line,
)
from src.bot.handlers.client_handlers import blocks_ice_rink_review_capture
from src.infrastructure.db import async_session_factory

logger = logging.getLogger(__name__)
router = Router(name="ice_going_ask")


def _when(row: dict) -> str:
    from zoneinfo import ZoneInfo

    today = datetime.now(ZoneInfo(MINSK_TZ)).date()
    return when_line(row["local_date"], row["starts_at_local"], row["ends_at_local"], today=today)


async def _ack(query: CallbackQuery) -> None:
    try:
        await query.answer()
    except TelegramBadRequest:
        pass


async def _edit(query: CallbackQuery, text: str, markup=None) -> None:
    msg = query.message
    if msg is None:
        return
    chat_id = getattr(getattr(msg, "chat", None), "id", None) or query.from_user.id
    mid = getattr(msg, "message_id", None)
    if mid is None:
        return
    try:
        await query.bot.edit_message_text(
            text,
            chat_id=chat_id,
            message_id=int(mid),
            reply_markup=markup,
            disable_web_page_preview=True,
        )
    except TelegramBadRequest:
        try:
            await query.bot.edit_message_reply_markup(chat_id=chat_id, message_id=int(mid), reply_markup=None)
        except TelegramBadRequest:
            pass


@router.callback_query(F.data.startswith("ig:"))
async def on_going_ask(query: CallbackQuery) -> None:
    parsed = parse_callback(query.data or "")
    if parsed is None or query.from_user is None:
        await _ack(query)
        return
    ask_id, action = parsed
    tid = int(query.from_user.id)
    now = datetime.now(timezone.utc)
    await _ack(query)
    try:
        if action == "w":
            async with async_session_factory() as session:
                row = await load_ask_for_telegram(session, ask_id, tid)
                if row is None or row["status"] != STATUS_NOTE:
                    return
            msg = query.message
            chat_id = getattr(getattr(msg, "chat", None), "id", None) or tid
            sent = await query.bot.send_message(
                chat_id=int(chat_id),
                text=note_prompt_text(),
                reply_markup=ForceReply(force_reply=True, selective=True),
                disable_web_page_preview=True,
            )
            mid = getattr(sent, "message_id", None)
            async with async_session_factory() as session:
                await mark_note_prompt(session, ask_id, tid, message_id=int(mid) if mid else None)
            return

        async with async_session_factory() as session:
            if action in ("y", "n"):
                row = await answer_went(session, ask_id, tid, went=action == "y", now=now)
            elif action in ("1", "2", "3"):
                row = await answer_load(
                    session,
                    ask_id,
                    tid,
                    level={"1": LOAD_CALM, "2": LOAD_OK, "3": LOAD_PACKED}[action],
                    now=now,
                )
            else:
                row = await answer_score(session, ask_id, tid, score=int(action[1]), now=now)
        if row is None:
            return
        place = str(row.get("arena_name") or "")
        when = _when(row)
        if row["status"] == STATUS_MISSED:
            await _edit(query, missed_text())
            return
        if row["status"] == STATUS_LOAD:
            await _edit(query, load_text(place=place, when=when), load_keyboard(ask_id))
            return
        if row["status"] == STATUS_ICE:
            await _edit(query, ice_text(), ice_keyboard(ask_id))
            return
        if row["status"] == STATUS_NOTE:
            thanks = score_thanks_text(place=place, score=int(row.get("ice_score") or 0))
            await _edit(query, thanks, note_keyboard(ask_id))
            msg = query.message
            mid = getattr(msg, "message_id", None)
            async with async_session_factory() as session:
                await mark_note_prompt(session, ask_id, tid, message_id=int(mid) if mid else None)
    except Exception:
        logger.exception("ice_going_ask callback failed ask_id=%s action=%s", ask_id, action)


@router.message(F.text)
async def on_ice_note(message: Message) -> None:
    body = message.text or ""
    if body.startswith("/") or message.from_user is None:
        raise SkipHandler()
    tid = int(message.from_user.id)
    if blocks_ice_rink_review_capture(tid):
        raise SkipHandler()
    reply_id = getattr(getattr(message, "reply_to_message", None), "message_id", None)
    try:
        async with async_session_factory() as session:
            outcome = await save_note(
                session,
                int(message.from_user.id),
                body,
                now=datetime.now(timezone.utc),
                reply_to_message_id=int(reply_id) if reply_id is not None else None,
            )
    except Exception:
        logger.exception("ice_going_ask note failed")
        raise SkipHandler() from None
    if outcome.kind == "skip":
        raise SkipHandler()
    try:
        if outcome.kind == "ok":
            await message.answer(note_saved_text(outcome.place))
        elif outcome.kind == "reject":
            await message.answer(note_rejected_text())
    except TelegramBadRequest:
        pass
