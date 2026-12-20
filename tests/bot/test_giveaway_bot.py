"""Бот: вход /start giveaway и админ-команды конкурса."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.bot import messages as msg
from src.bot.handlers import admin_handlers
from src.bot.start_entry import start_entry_reply

BASE = "https://glide.test"


def test_start_giveaway_opens_contest_screen() -> None:
    reply = start_entry_reply("giveaway", webapp_base_url=BASE + "/")
    assert reply is not None
    assert reply["url"] == f"{BASE}/webapp/giveaway?startapp=giveaway"
    assert reply["text"] == msg.CLIENT_START_ENTRY_GIVEAWAY
    assert reply["button_text"] == msg.CLIENT_BUTTON_START_ENTRY_GIVEAWAY
    assert "—" not in reply["text"]
    assert "Разыгрываем сертификат JUSTSKATE.BY на коньки." in reply["text"]


def test_start_giveaway_ref_opens_contest_with_ref() -> None:
    reply = start_entry_reply("giveaway_ref_7820123456", webapp_base_url=BASE + "/")
    assert reply is not None
    assert reply["url"] == f"{BASE}/webapp/giveaway?ref=7820123456"
    assert reply["text"] == msg.CLIENT_START_ENTRY_GIVEAWAY


@pytest.mark.asyncio
async def test_admin_story_requires_admin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(admin_handlers, "_is_admin", lambda _uid: False)
    message = MagicMock()
    message.from_user = SimpleNamespace(id=1)
    message.text = "/giveaway_story fan.one"
    message.answer = AsyncMock()
    await admin_handlers.cmd_giveaway_story(message)
    message.answer.assert_awaited()
    assert message.answer.await_args.args[0] == msg.ADMIN_NO_ACCESS


@pytest.mark.asyncio
async def test_admin_export_sends_csv(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(admin_handlers, "_is_admin", lambda _uid: True)

    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    async def _export(_session):
        return {
            "participant_count": 2,
            "ticket_count": 7,
            "csv": "telegram_id,instagram\n1,aaa\n",
            "participants": [],
        }

    monkeypatch.setattr(admin_handlers, "async_session_factory", lambda: _Session())
    monkeypatch.setattr("src.application.giveaway.export_tickets", _export)

    message = MagicMock()
    message.from_user = SimpleNamespace(id=42)
    message.answer_document = AsyncMock()
    await admin_handlers.cmd_giveaway_export(message)
    message.answer_document.assert_awaited()
    kwargs = message.answer_document.await_args.kwargs
    assert "Участников: 2" in kwargs["caption"]
    assert "Билетов: 7" in kwargs["caption"]


@pytest.mark.asyncio
async def test_admin_ban_requires_admin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(admin_handlers, "_is_admin", lambda _uid: False)
    message = MagicMock()
    message.from_user = SimpleNamespace(id=1)
    message.text = "/giveaway_ban fan.one"
    message.answer = AsyncMock()
    await admin_handlers.cmd_giveaway_ban(message)
    message.answer.assert_awaited()
    assert message.answer.await_args.args[0] == msg.ADMIN_NO_ACCESS
