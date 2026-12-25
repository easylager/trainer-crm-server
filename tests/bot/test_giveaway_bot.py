"""Бот: вход /start giveaway и админ-команды розыгрыша."""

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
    assert "Розыгрыш коньков: сертификат на 400 BYN" in reply["text"]
    assert '<a href="https://www.instagram.com/glide.club/">glide.club</a>' in reply["text"]
    assert '<a href="https://instagram.com/justskate.by">justskate.by</a>' in reply["text"]
    assert "@glide" not in reply["text"] and "@justskate" not in reply["text"]
    assert "22 января" in reply["text"] and "21 января" not in reply["text"]
    assert reply["photo"] == "giveaway"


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
    assert "Шансов: 7" in kwargs["caption"]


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


def _start_message(payload: str) -> MagicMock:
    message = MagicMock()
    message.text = f"/start {payload}"
    message.from_user = MagicMock(id=7_500_000_123, username="giveaway_user")
    message.answer = AsyncMock()
    message.answer_photo = AsyncMock()
    return message


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", ["giveaway", "giveaway_ref_7820123456"])
async def test_cmd_start_giveaway_sends_poster(monkeypatch: pytest.MonkeyPatch, payload: str) -> None:
    from src.bot.handlers import client_handlers

    monkeypatch.setattr(client_handlers, "Settings", lambda: _giveaway_settings())
    message = _start_message(payload)
    await client_handlers.cmd_start(message)
    message.answer_photo.assert_awaited_once()
    message.answer.assert_not_awaited()
    kwargs = message.answer_photo.await_args.kwargs
    assert kwargs["caption"] == msg.CLIENT_START_ENTRY_GIVEAWAY
    assert kwargs["parse_mode"] == "HTML"
    assert str(kwargs["photo"].path).endswith("static/webapp/giveaway-banner.jpg")
    button = kwargs["reply_markup"].inline_keyboard[0][0]
    assert button.text == msg.CLIENT_BUTTON_START_ENTRY_GIVEAWAY
    assert "/webapp/giveaway" in button.web_app.url


@pytest.mark.asyncio
async def test_cmd_start_giveaway_falls_back_to_text_when_photo_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.bot.handlers import client_handlers

    monkeypatch.setattr(client_handlers, "Settings", lambda: _giveaway_settings())
    message = _start_message("giveaway")
    message.answer_photo = AsyncMock(side_effect=RuntimeError("upload failed"))
    await client_handlers.cmd_start(message)
    message.answer.assert_awaited_once()
    assert message.answer.await_args.args[0] == msg.CLIENT_START_ENTRY_GIVEAWAY
    assert message.answer.await_args.kwargs["disable_web_page_preview"] is True
    assert message.answer.await_args.kwargs["parse_mode"] == "HTML"


@pytest.mark.asyncio
async def test_cmd_start_giveaway_falls_back_to_text_without_poster(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    from src.bot.handlers import client_handlers

    monkeypatch.setattr(client_handlers, "Settings", lambda: _giveaway_settings())
    monkeypatch.setattr(client_handlers, "_GIVEAWAY_POSTER_PATH", tmp_path / "missing.jpg")
    message = _start_message("giveaway")
    await client_handlers.cmd_start(message)
    message.answer_photo.assert_not_awaited()
    message.answer.assert_awaited_once()
    assert message.answer.await_args.args[0] == msg.CLIENT_START_ENTRY_GIVEAWAY


@pytest.mark.asyncio
async def test_cmd_start_other_entry_has_no_poster(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.bot.handlers import client_handlers

    monkeypatch.setattr(client_handlers, "Settings", lambda: _giveaway_settings())
    message = _start_message("unknown_thing")
    await client_handlers.cmd_start(message)
    message.answer_photo.assert_not_awaited()
    message.answer.assert_awaited_once()


@pytest.mark.asyncio
async def test_admin_giveaway_command_opens_admin_page(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(admin_handlers, "_is_admin", lambda _uid: True)
    monkeypatch.setattr(admin_handlers, "Settings", lambda: SimpleNamespace(webapp_base_url=BASE + "/"))
    message = MagicMock()
    message.from_user = SimpleNamespace(id=42)
    message.answer = AsyncMock()
    await admin_handlers.cmd_giveaway(message)
    button = message.answer.await_args.kwargs["reply_markup"].inline_keyboard[0][0]
    assert button.web_app.url == f"{BASE}/webapp/admin-giveaway"


@pytest.mark.asyncio
async def test_admin_giveaway_command_requires_admin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(admin_handlers, "_is_admin", lambda _uid: False)
    message = MagicMock()
    message.from_user = SimpleNamespace(id=1)
    message.answer = AsyncMock()
    await admin_handlers.cmd_giveaway(message)
    assert message.answer.await_args.args[0] == msg.ADMIN_NO_ACCESS


def test_admin_menu_lists_giveaway_page() -> None:
    from src.bot.admin_bot_commands import ADMIN_BOT_COMMANDS

    assert "giveaway" in [c.command for c in ADMIN_BOT_COMMANDS]
    assert ADMIN_BOT_COMMANDS[0].command == "giveaway"


def _giveaway_settings(**over) -> SimpleNamespace:
    base = {
        "webapp_base_url": BASE + "/",
        "giveaway_banner_enabled": True,
        "giveaway_starts_at": "2026-12-20T00:00:00+03:00",
        "giveaway_ends_at": "2027-01-22T23:59:59+03:00",
    }
    base.update(over)
    return SimpleNamespace(**base)


def _giveaway_command_message() -> MagicMock:
    message = MagicMock()
    message.text = "/giveaway"
    message.from_user = MagicMock(id=7_500_000_123, username="giveaway_user")
    message.answer = AsyncMock()
    message.answer_photo = AsyncMock()
    return message


@pytest.mark.asyncio
async def test_client_giveaway_command_sends_poster_while_active(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.bot.handlers import client_handlers

    monkeypatch.setattr(client_handlers, "Settings", lambda: _giveaway_settings())
    message = _giveaway_command_message()
    await client_handlers.cmd_giveaway(message)
    message.answer_photo.assert_awaited_once()
    message.answer.assert_not_awaited()
    kwargs = message.answer_photo.await_args.kwargs
    assert kwargs["caption"] == msg.CLIENT_START_ENTRY_GIVEAWAY
    assert str(kwargs["photo"].path).endswith("static/webapp/giveaway-banner.jpg")
    button = kwargs["reply_markup"].inline_keyboard[0][0]
    assert button.text == msg.CLIENT_BUTTON_START_ENTRY_GIVEAWAY
    assert button.web_app.url == f"{BASE}/webapp/giveaway"


@pytest.mark.asyncio
async def test_client_giveaway_command_falls_back_to_text_when_photo_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.bot.handlers import client_handlers

    monkeypatch.setattr(client_handlers, "Settings", lambda: _giveaway_settings())
    message = _giveaway_command_message()
    message.answer_photo = AsyncMock(side_effect=RuntimeError("upload failed"))
    await client_handlers.cmd_giveaway(message)
    message.answer.assert_awaited_once()
    assert message.answer.await_args.args[0] == msg.CLIENT_START_ENTRY_GIVEAWAY
    assert message.answer.await_args.kwargs["disable_web_page_preview"] is True
    button = message.answer.await_args.kwargs["reply_markup"].inline_keyboard[0][0]
    assert button.web_app.url == f"{BASE}/webapp/giveaway"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "over",
    [
        {"giveaway_ends_at": "2026-12-20T12:00:00+03:00"},
        {"webapp_base_url": "http://glide.test"},
    ],
)
async def test_client_giveaway_command_closed_when_inactive(monkeypatch: pytest.MonkeyPatch, over: dict) -> None:
    from src.bot.handlers import client_handlers

    monkeypatch.setattr(client_handlers, "Settings", lambda: _giveaway_settings(**over))
    message = _giveaway_command_message()
    await client_handlers.cmd_giveaway(message)
    message.answer_photo.assert_not_awaited()
    message.answer.assert_awaited_once_with(msg.CLIENT_GIVEAWAY_CLOSED)
    assert "—" not in msg.CLIENT_GIVEAWAY_CLOSED


@pytest.mark.asyncio
async def test_client_giveaway_command_ignores_banner_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """Выключенный баннер Mini App не закрывает розыгрыш: /giveaway шлёт карточку, пока конкурс идёт."""
    from src.bot.handlers import client_handlers

    monkeypatch.setattr(client_handlers, "Settings", lambda: _giveaway_settings(giveaway_banner_enabled=False))
    message = _giveaway_command_message()
    await client_handlers.cmd_giveaway(message)
    message.answer.assert_not_awaited()
    message.answer_photo.assert_awaited_once()
    assert message.answer_photo.await_args.kwargs["caption"] == msg.CLIENT_START_ENTRY_GIVEAWAY


@pytest.mark.asyncio
async def test_client_giveaway_command_upcoming_says_soon(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.bot.handlers import client_handlers

    monkeypatch.setattr(
        client_handlers,
        "Settings",
        lambda: _giveaway_settings(
            giveaway_starts_at="2099-01-01T00:00:00+03:00", giveaway_ends_at="2099-02-01T00:00:00+03:00"
        ),
    )
    message = _giveaway_command_message()
    await client_handlers.cmd_giveaway(message)
    message.answer_photo.assert_not_awaited()
    message.answer.assert_awaited_once_with(msg.CLIENT_GIVEAWAY_UPCOMING)
    assert "—" not in msg.CLIENT_GIVEAWAY_UPCOMING


_PHASE_WINDOWS = {
    "upcoming": {
        "giveaway_starts_at": "2099-01-01T00:00:00+03:00",
        "giveaway_ends_at": "2099-02-01T00:00:00+03:00",
    },
    "ended": {"giveaway_ends_at": "2026-12-20T12:00:00+03:00"},
    "open": {},
    "open_banner_off": {"giveaway_banner_enabled": False},
}


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", ["giveaway", "giveaway_ref_7820123456"])
@pytest.mark.parametrize("phase", list(_PHASE_WINDOWS))
async def test_cmd_start_giveaway_respects_phase(
    monkeypatch: pytest.MonkeyPatch, payload: str, phase: str
) -> None:
    """/start giveaway и реферальная ссылка отвечают по фазе розыгрыша, как /giveaway."""
    from src.bot.handlers import client_handlers

    monkeypatch.setattr(
        client_handlers, "Settings", lambda: _giveaway_settings(**_PHASE_WINDOWS[phase])
    )
    message = _start_message(payload)
    await client_handlers.cmd_start(message)
    if phase == "upcoming":
        message.answer_photo.assert_not_awaited()
        message.answer.assert_awaited_once_with(msg.CLIENT_GIVEAWAY_UPCOMING)
    elif phase == "ended":
        message.answer_photo.assert_not_awaited()
        message.answer.assert_awaited_once_with(msg.CLIENT_GIVEAWAY_CLOSED)
    else:
        message.answer.assert_not_awaited()
        message.answer_photo.assert_awaited_once()
        kwargs = message.answer_photo.await_args.kwargs
        assert kwargs["caption"] == msg.CLIENT_START_ENTRY_GIVEAWAY
        button = kwargs["reply_markup"].inline_keyboard[0][0]
        assert button.text == msg.CLIENT_BUTTON_START_ENTRY_GIVEAWAY
        if payload.startswith("giveaway_ref_"):
            assert button.web_app.url == f"{BASE}/webapp/giveaway?ref=7820123456"


def _command_names(handler) -> set[str]:
    from aiogram.filters import Command, CommandStart

    names: set[str] = set()
    for f in handler.filters or []:
        if isinstance(f.callback, (Command, CommandStart)):
            names.update(str(c) for c in f.callback.commands)
    return names


def test_admin_catch_all_message_handler_is_last() -> None:
    """Общий on_admin_message без фильтров должен стоять после всех команд админ-бота,
    иначе он перехватывает /giveaway и остальные команды, зарегистрированные ниже."""
    handlers = admin_handlers.router.message.handlers
    names = [h.callback.__name__ for h in handlers]
    assert names[-1] == "on_admin_message"
    assert handlers[-1].filters in (None, [], ())
    catch_all_index = names.index("on_admin_message")
    assert names.count("on_admin_message") == 1

    required = {
        "giveaway",
        "giveaway_story",
        "giveaway_idea",
        "giveaway_unstory",
        "giveaway_export",
        "giveaway_ban",
        "giveaway_unban",
        "referral_balance",
        "referral_adjust",
    }
    seen: set[str] = set()
    for index, handler in enumerate(handlers):
        commands = _command_names(handler)
        if commands:
            assert index < catch_all_index, f"{handler.callback.__name__} стоит после on_admin_message"
            seen.update(commands)
    assert required <= seen


def test_admin_bot_routers_before_admin_have_no_catch_all() -> None:
    """winter_admin_router и winter_ops_router подключены раньше admin_router:
    в них не должно быть message-хэндлеров без фильтров, которые съели бы /giveaway."""
    from src.bot.winter_admin_bot import ops_router
    from src.bot.winter_bot import admin_router as winter_admin_router

    for router in (winter_admin_router, ops_router):
        assert not router.sub_routers
        for handler in router.message.handlers:
            assert handler.filters, f"{router.name}: {handler.callback.__name__} без фильтров"


@pytest.mark.asyncio
async def test_admin_giveaway_idea_and_reject(monkeypatch, db_session):
    from sqlalchemy import text

    from src.application.giveaway import register_instagram, submit_idea
    from src.infrastructure.db import async_session_factory

    monkeypatch.setenv("GIVEAWAY_STARTS_AT", "2026-12-20T00:00:00+03:00")
    monkeypatch.setenv("GIVEAWAY_ENDS_AT", "2099-01-22T23:59:59+03:00")
    monkeypatch.setattr(admin_handlers, "_is_admin", lambda uid: uid == 42)
    monkeypatch.setattr(admin_handlers, "async_session_factory", async_session_factory)
    notify = AsyncMock()
    monkeypatch.setattr("src.application.trainer_relay_delivery.send_client_plain_notification", notify)
    tid = 7820123456

    cid = (await db_session.execute(
        text("INSERT INTO clients (first_name, telegram_id, is_sandbox) VALUES ('Fan', :tid, false) RETURNING id"),
        {"tid": tid},
    )).scalar_one()
    await register_instagram(db_session, client_id=cid, telegram_id=tid, raw_nick="bot.fan")
    await submit_idea(db_session, telegram_id=tid, raw_idea="Покажи <b>цены</b> & время")
    message = MagicMock(from_user=SimpleNamespace(id=42), text="/giveaway_idea @bot.fan", answer=AsyncMock())
    await admin_handlers.cmd_giveaway_idea(message)
    args = message.answer.await_args
    assert "&lt;b&gt;цены&lt;/b&gt; &amp; время" in args.args[0]
    button = args.kwargs["reply_markup"].inline_keyboard[0][0]
    assert button.text == "Отклонить идею"
    callback = MagicMock(from_user=SimpleNamespace(id=1), data=button.callback_data, answer=AsyncMock())
    await admin_handlers.on_giveaway_reject_idea(callback)
    assert callback.answer.await_args.args[0] == msg.ADMIN_NO_ACCESS
    notify.assert_not_awaited()
    callback.from_user.id = 42
    await admin_handlers.on_giveaway_reject_idea(callback)
    await admin_handlers.on_giveaway_reject_idea(callback)
    notify.assert_awaited_once()
    assert notify.await_args.kwargs["telegram_chat_id"] == tid
    assert "новую идею" in notify.await_args.kwargs["html_text"]
    await admin_handlers.cmd_giveaway_idea(message)
    assert "Отклонена" in message.answer.await_args.args[0]
    assert message.answer.await_args.kwargs["reply_markup"] is None
