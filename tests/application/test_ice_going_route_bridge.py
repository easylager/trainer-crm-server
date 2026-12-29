"""Мост «Я иду» → «Ледовый маршрут»: напоминание, умный опрос и ссылка на сеанс."""

from __future__ import annotations

import json
import re
from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from sqlalchemy import text

from src.application import ice_going_checkin as bridge
from src.application import ice_route_catalog
from src.application.ice_going_ask import STATUS_ICE, STATUS_LOAD, STATUS_NOTE, load_keyboard, send_due
from src.bot.handlers import ice_going_ask_handlers as handlers
from tests.api.test_ice_invites import _insert_session
from tests.api.test_ice_route import _arena
from tests.api.test_ice_session_going import _client_row, _rink_and_session, _tid
from tests.api.test_public_arenas import _add_future_session
from tests.api.test_public_place_page import _client, _place

MINSK = ZoneInfo("Europe/Minsk")
# 17:00 по Минску, далеко от любых засеянных сеансов.
NOW = datetime(2031, 1, 15, 14, 0, tzinfo=UTC)
BASE = "https://glide.example"


@pytest.fixture
def route(monkeypatch):
    rinks = tuple(replace(r, city=f"Мост-тест {r.city}") for r in ice_route_catalog.RINKS)
    monkeypatch.setattr(ice_route_catalog, "RINKS", rinks)
    monkeypatch.setattr(bridge, "_webapp_base", lambda: BASE)
    monkeypatch.setattr(bridge, "is_quiet_hours_bypass_active", lambda: False)
    return rinks


def _bot(message_id: int = 55) -> AsyncMock:
    bot = AsyncMock()
    bot.send_message = AsyncMock(return_value=SimpleNamespace(message_id=message_id))
    return bot


async def _person(db) -> tuple[int, int]:
    tid = _tid()
    return await _client_row(db, telegram_id=tid), tid


async def _child(db, account: int) -> int:
    cid = int(await db.scalar(text("INSERT INTO clients (first_name, is_sandbox) VALUES ('Kid', false) RETURNING id")))
    await db.execute(
        text(
            "INSERT INTO client_profile_links (account_telegram_id, profile_client_id, role) VALUES (:a, :c, 'guardian')"
        ),
        {"a": account, "c": cid},
    )
    return cid


async def _go(db, client_id: int, sid: int) -> None:
    await db.execute(
        text("INSERT INTO ice_session_goings (client_id, ice_session_id) VALUES (:c, :s)"), {"c": client_id, "s": sid}
    )


async def _visit(db, account: int, sid: int, *, stored_id: int | None = None) -> None:
    await db.execute(
        text("""
            INSERT INTO ice_route_visits (account_key, arena_id, rink_id, visited_at, ice_session_id, session_start, session_kind)
            SELECT :a, arena_id, 0, starts_at_utc, :stored, starts_at_utc, kind FROM ice_sessions WHERE id = :s
            """),
        {"a": account, "s": sid, "stored": stored_id or sid},
    )


async def _reminded(db, client_id: int, sid: int):
    return await db.scalar(
        text("SELECT checkin_reminded_at FROM ice_session_goings WHERE client_id = :c AND ice_session_id = :s"),
        {"c": client_id, "s": sid},
    )


async def _going_now(db, *, offset: timedelta = timedelta(minutes=-5), index: int = 0, **slot):
    aid = await _arena(db, index)
    sid = await _insert_session(db, aid, starts_at=NOW + offset, **slot)
    cid, tid = await _person(db)
    await _go(db, cid, sid)
    return aid, sid, cid, tid


def test_copy_is_plain_and_escapes_place() -> None:
    body = bridge.reminder_text(place="Каток <A>", starts_at=NOW, now=NOW)
    assert "уже начался" in body and "Ледовом маршруте" in body and "&lt;A&gt;" in body and "—" not in body
    assert bridge.checkin_url(BASE + "/", 0) == BASE + "/webapp/client-me?ice_route=0"


async def test_reminder_opens_rink_checkin_once(route, db_session) -> None:
    _, sid, cid, tid = await _going_now(db_session, index=3)
    bot = _bot()
    assert await bridge.send_checkin_reminders(db_session, bot, now=NOW) == 1
    sent = bot.send_message.await_args.kwargs
    assert sent["chat_id"] == tid
    assert "уже начался" in sent["text"]
    button = sent["reply_markup"].inline_keyboard[0][0]
    assert button.text == "Отметить визит"
    assert button.web_app.url == f"{BASE}/webapp/client-me?ice_route=3"
    assert await _reminded(db_session, cid, sid) == NOW

    assert await bridge.send_checkin_reminders(db_session, bot, now=NOW + timedelta(minutes=1)) == 0
    assert await bridge.claim_reminder(db_session, account_key=tid, ice_session_id=sid, now=NOW) == []
    bot.send_message.assert_awaited_once()


@pytest.mark.parametrize(
    ("minutes", "expected"),
    [(15, 0), (11, 0), (10, 1), (1, 1), (0, 1), (-14, 1), (-15, 0), (-90, 0)],
)
async def test_reminder_window(route, db_session, minutes: int, expected: int) -> None:
    await _going_now(db_session, offset=timedelta(minutes=minutes))
    bot = _bot()
    assert await bridge.send_checkin_reminders(db_session, bot, now=NOW) == expected
    if expected:
        body = bot.send_message.await_args.kwargs["text"]
        if minutes > 0:
            assert body.startswith("Через ") and "уже начался" not in body
        else:
            assert "уже начался" in body


async def test_finished_session_is_not_reminded(route, db_session, monkeypatch) -> None:
    monkeypatch.setattr(bridge, "REMIND_AFTER", timedelta(hours=2))
    await _going_now(db_session, offset=timedelta(minutes=-60))
    assert await bridge.send_checkin_reminders(db_session, _bot(), now=NOW) == 0


async def test_open_ice_is_eligible(route, db_session) -> None:
    await _going_now(db_session, kind="open_ice")
    assert await bridge.send_checkin_reminders(db_session, _bot(), now=NOW) == 1


@pytest.mark.parametrize("slot", [{"kind": "hockey_practice"}, {"status": "cancelled"}])
async def test_ineligible_session(route, db_session, slot: dict) -> None:
    await _going_now(db_session, **slot)
    assert await bridge.send_checkin_reminders(db_session, _bot(), now=NOW) == 0


async def test_stale_session_is_skipped(route, db_session) -> None:
    _, sid, _, _ = await _going_now(db_session)
    await db_session.execute(
        text("UPDATE ice_sessions SET valid_until = :v WHERE id = :s"), {"v": NOW - timedelta(minutes=1), "s": sid}
    )
    assert await bridge.send_checkin_reminders(db_session, _bot(), now=NOW) == 0


async def test_only_rinks_where_checkin_works(route, db_session) -> None:
    outside, _ = await _rink_and_session(db_session)
    no_gps = await _arena(db_session, 1, lat=None)
    closed = await _arena(db_session, 2)
    await db_session.execute(
        text("UPDATE arena_profiles SET schedule_mode = 'season_closed' WHERE arena_id = :a"), {"a": closed}
    )
    cid, _ = await _person(db_session)
    for aid in (outside, no_gps, closed):
        await _go(db_session, cid, await _insert_session(db_session, aid, starts_at=NOW - timedelta(minutes=5)))
    assert await bridge.send_checkin_reminders(db_session, _bot(), now=NOW) == 0


async def test_sandbox_and_unreachable_clients_are_skipped(route, db_session) -> None:
    aid = await _arena(db_session, 0)
    sid = await _insert_session(db_session, aid, starts_at=NOW - timedelta(minutes=5))
    sandbox, _ = await _person(db_session)
    await db_session.execute(text("UPDATE clients SET is_sandbox = true WHERE id = :c"), {"c": sandbox})
    nobody = int(await db_session.scalar(text("INSERT INTO clients (first_name) VALUES ('Nobody') RETURNING id")))
    surrogate = await _client_row(db_session, telegram_id=-_tid())
    for cid in (sandbox, nobody, surrogate):
        await _go(db_session, cid, sid)
    assert await bridge.send_checkin_reminders(db_session, _bot(), now=NOW) == 0


@pytest.mark.parametrize(("hour", "minute", "expected"), [(7, 59, 0), (8, 0, 1), (21, 59, 1), (22, 0, 0)])
async def test_quiet_hours(route, db_session, hour: int, minute: int, expected: int) -> None:
    now = datetime(2031, 1, 15, hour, minute, tzinfo=MINSK).astimezone(UTC)
    aid = await _arena(db_session, 0)
    sid = await _insert_session(db_session, aid, starts_at=now - timedelta(minutes=5))
    cid, _ = await _person(db_session)
    await _go(db_session, cid, sid)
    assert await bridge.send_checkin_reminders(db_session, _bot(), now=now) == expected


async def test_checked_in_account_is_not_reminded(route, db_session) -> None:
    _, sid, cid, tid = await _going_now(db_session, offset=timedelta(minutes=-5))
    await _visit(db_session, tid, sid)
    assert await bridge.send_checkin_reminders(db_session, _bot(), now=NOW) == 0
    assert await _reminded(db_session, cid, sid) is None


async def test_visit_matching_by_account_and_slot(route, db_session) -> None:
    aid, sid, cid, tid = await _going_now(db_session)
    other, other_tid = await _person(db_session)
    later = await _insert_session(db_session, aid, starts_at=NOW + timedelta(hours=2))
    await _visit(db_session, other_tid, sid)
    await _visit(db_session, tid, later)
    assert not await bridge.has_route_visit(db_session, client_id=cid, ice_session_id=sid)
    assert await bridge.has_route_visit(db_session, client_id=other, ice_session_id=sid)

    # Сеанс пересоздали: id другой, но каток, время и вид те же.
    await _visit(db_session, tid, sid, stored_id=sid + 10_000_000)
    assert await bridge.has_route_visit(db_session, client_id=cid, ice_session_id=sid)
    kid = await _child(db_session, tid)
    assert await bridge.has_route_visit(db_session, client_id=kid, ice_session_id=sid)


async def test_training_visit_does_not_count_as_session(route, db_session) -> None:
    aid, sid, cid, tid = await _going_now(db_session)
    await db_session.execute(
        text("""
            INSERT INTO ice_route_visits (account_key, arena_id, rink_id, visited_at, training_date)
            VALUES (:a, :aid, 0, :now, :d)
            """),
        {"a": tid, "aid": aid, "now": NOW, "d": NOW.date()},
    )
    assert not await bridge.has_route_visit(db_session, client_id=cid, ice_session_id=sid)


async def test_family_profiles_share_one_reminder(route, db_session) -> None:
    aid = await _arena(db_session, 0)
    sid = await _insert_session(db_session, aid, starts_at=NOW - timedelta(minutes=5))
    parent, tid = await _person(db_session)
    kid = await _child(db_session, tid)
    await _go(db_session, kid, sid)
    bot = _bot()
    assert await bridge.send_checkin_reminders(db_session, bot, now=NOW) == 1
    assert bot.send_message.await_args.kwargs["chat_id"] == tid
    await _go(db_session, parent, sid)
    assert await bridge.send_checkin_reminders(db_session, bot, now=NOW) == 0
    bot.send_message.assert_awaited_once()


async def test_family_profiles_in_one_batch(route, db_session) -> None:
    _, sid, parent, tid = await _going_now(db_session)
    kid = await _child(db_session, tid)
    await _go(db_session, kid, sid)
    assert await bridge.send_checkin_reminders(db_session, _bot(), now=NOW) == 1
    assert await _reminded(db_session, parent, sid) == NOW
    assert await _reminded(db_session, kid, sid) == NOW


@pytest.mark.parametrize(
    "error",
    [
        TelegramForbiddenError(method=MagicMock(), message="bot was blocked by the user"),
        TelegramBadRequest(method=MagicMock(), message="Bad Request: chat not found"),
    ],
)
async def test_blocked_user_is_not_retried(route, db_session, error: Exception) -> None:
    _, sid, cid, _ = await _going_now(db_session)
    bot = _bot()
    bot.send_message.side_effect = error
    assert await bridge.send_checkin_reminders(db_session, bot, now=NOW) == 0
    assert await _reminded(db_session, cid, sid) == NOW
    assert await bridge.send_checkin_reminders(db_session, bot, now=NOW) == 0
    bot.send_message.assert_awaited_once()


async def test_transient_error_releases_claim(route, db_session) -> None:
    _, sid, cid, _ = await _going_now(db_session)
    bot = _bot()
    bot.send_message.side_effect = RuntimeError("timeout")
    assert await bridge.send_checkin_reminders(db_session, bot, now=NOW) == 0
    assert await _reminded(db_session, cid, sid) is None
    assert await bridge.send_checkin_reminders(db_session, _bot(), now=NOW) == 1


async def test_claim_is_committed_before_send(route, db_session, monkeypatch) -> None:
    await _going_now(db_session)
    events: list[str] = []
    commit = db_session.commit

    async def spy_commit():
        events.append("commit")
        await commit()

    async def spy_send(**_):
        events.append("send")
        return SimpleNamespace(message_id=1)

    monkeypatch.setattr(db_session, "commit", spy_commit)
    bot = _bot()
    bot.send_message.side_effect = spy_send
    assert await bridge.send_checkin_reminders(db_session, bot, now=NOW) == 1
    assert events[:2] == ["commit", "send"]


async def test_no_reminder_without_https_webapp_or_column(route, db_session, monkeypatch) -> None:
    _, sid, cid, _ = await _going_now(db_session)
    monkeypatch.setattr(bridge, "_webapp_base", lambda: None)
    assert await bridge.send_checkin_reminders(db_session, _bot(), now=NOW) == 0
    monkeypatch.setattr(bridge, "_webapp_base", lambda: BASE)
    monkeypatch.setattr(bridge, "reminder_column_ready", AsyncMock(return_value=False))
    assert await bridge.send_checkin_reminders(db_session, _bot(), now=NOW) == 0
    assert await _reminded(db_session, cid, sid) is None


def test_loop_is_wired_into_notification_service() -> None:
    from pathlib import Path

    from src.bot import ice_going_ask_loop

    assert callable(ice_going_ask_loop.run_ice_going_checkin_loop)
    service = (Path(ice_going_ask_loop.__file__).parent / "notification_service.py").read_text(encoding="utf-8")
    assert "asyncio.create_task(run_ice_going_checkin_loop(client_bot)" in service


async def _ask(db, sid: int) -> dict:
    row = (await db.execute(text("SELECT * FROM ice_going_asks WHERE ice_session_id = :s"), {"s": sid})).mappings()
    return dict(row.one())


def _callback(data: str, tid: int) -> SimpleNamespace:
    return SimpleNamespace(
        data=data,
        from_user=SimpleNamespace(id=tid),
        message=SimpleNamespace(chat=SimpleNamespace(id=tid), message_id=55),
        bot=AsyncMock(),
        answer=AsyncMock(),
    )


async def test_checked_in_ask_starts_with_load_and_flows_to_note(app_use_test_db, db_session, monkeypatch) -> None:
    monkeypatch.setattr("src.application.ice_going_ask.is_within_notification_hours", lambda: True)
    aid, _ = await _rink_and_session(db_session)
    sid = await _insert_session(db_session, aid, starts_at=NOW - timedelta(hours=3))
    cid, tid = await _person(db_session)
    await _go(db_session, cid, sid)
    await _visit(db_session, tid, sid)

    bot = _bot()
    assert await send_due(db_session, bot, now=NOW) == 1
    ask = await _ask(db_session, sid)
    assert ask["status"] == STATUS_LOAD and ask["went"] is True
    assert ask["sent_at"] == NOW and ask["answered_at"] == NOW and ask["telegram_message_id"] == 55
    assert ask["arena_id"] == aid
    sent = bot.send_message.await_args.kwargs
    assert "Получилось" not in sent["text"]
    assert "Ледовом маршруте" in sent["text"] and "Сколько было народу" in sent["text"]
    assert "—" not in sent["text"]
    assert sent["reply_markup"] == load_keyboard(ask["id"])

    monkeypatch.setattr(handlers, "async_session_factory", lambda: nullcontext(db_session))
    load = _callback(f"ig:{ask['id']}:2", tid)
    await handlers.on_going_ask(load)
    assert (await _ask(db_session, sid))["status"] == STATUS_ICE
    assert "А как лёд?" in load.bot.edit_message_text.await_args.args[0]

    score = _callback(f"ig:{ask['id']}:r4", tid)
    await handlers.on_going_ask(score)
    ask = await _ask(db_session, sid)
    assert ask["status"] == STATUS_NOTE and ask["load_level"] == 2 and ask["ice_score"] == 4
    assert "Написать отзыв" in score.bot.edit_message_text.await_args.args[0]


async def test_ask_without_own_visit_keeps_question(app_use_test_db, db_session, monkeypatch) -> None:
    monkeypatch.setattr("src.application.ice_going_ask.is_within_notification_hours", lambda: True)
    aid, _ = await _rink_and_session(db_session)
    sid = await _insert_session(db_session, aid, starts_at=NOW - timedelta(hours=3))
    cid, _ = await _person(db_session)
    await _go(db_session, cid, sid)
    await _visit(db_session, _tid(), sid)
    bot = _bot()
    assert await send_due(db_session, bot, now=NOW) == 1
    ask = await _ask(db_session, sid)
    assert ask["status"] == "sent" and ask["went"] is None and ask["answered_at"] is None
    assert "Получилось выйти на лёд?" in bot.send_message.await_args.kwargs["text"]


async def test_checked_in_ask_blocked_and_retried(app_use_test_db, db_session, monkeypatch) -> None:
    monkeypatch.setattr("src.application.ice_going_ask.is_within_notification_hours", lambda: True)
    aid, _ = await _rink_and_session(db_session)
    sid = await _insert_session(db_session, aid, starts_at=NOW - timedelta(hours=3))
    cid, tid = await _person(db_session)
    await _go(db_session, cid, sid)
    await _visit(db_session, tid, sid)
    bot = _bot()
    bot.send_message.side_effect = RuntimeError("timeout")
    assert await send_due(db_session, bot, now=NOW) == 0
    bot.send_message.side_effect = TelegramForbiddenError(method=MagicMock(), message="blocked")
    assert await send_due(db_session, bot, now=NOW) == 0
    assert (await _ask(db_session, sid))["status"] == "blocked"


async def test_place_page_preselects_invited_session(app_use_test_db, db_session) -> None:
    place = await _place(db_session)
    first = await _add_future_session(db_session, place["arena_id"], days_ahead=1, starts_at_local="10:00")
    invited = await _add_future_session(db_session, place["arena_id"], days_ahead=2, starts_at_local="18:45")
    await db_session.commit()
    async with _client() as http:
        resp = await http.get(f"{place['path']}?s={invited}")
    assert resp.status_code == 200
    html = resp.text
    assert '<section class="b-sec" id="plan">' in html
    plan = html.split('id="plan"', 1)[1].split("</section>", 1)[0]
    assert "18:45" in plan
    assert f'data-session-id="{invited}"' in plan
    assert f"session_id={invited}&amp;action=go" in plan or f"session_id={invited}&action=go" in plan
    assert f'data-session-id="{first}"' not in plan
    assert "Я иду" in plan


async def test_place_page_keeps_invited_session_past_the_week(app_use_test_db, db_session) -> None:
    place = await _place(db_session)
    near = await _add_future_session(db_session, place["arena_id"], days_ahead=1, starts_at_local="10:00")
    far = await _add_future_session(db_session, place["arena_id"], days_ahead=7, starts_at_local="18:45")
    await db_session.commit()

    async def boot(sid: int) -> dict:
        async with _client() as http:
            resp = await http.get(f"{place['path']}?s={sid}")
        assert resp.status_code == 200
        assert f'data-session-id="{sid}"' in resp.text.split('id="plan"', 1)[1].split("</section>", 1)[0]
        return json.loads(re.search(r'id="place-share-data">(.*?)</script>', resp.text, re.S).group(1))

    data = await boot(far)
    ids = [s["id"] for d in data["days"] for s in d["sessions"]]
    assert data["sessionId"] == far and ids == [near, far]
    data = await boot(near)
    assert [s["id"] for d in data["days"] for s in d["sessions"]] == [near]


async def test_migration_round_trip(db_session, monkeypatch) -> None:
    from importlib import import_module

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    migration = import_module("migrations.versions.0347_going_checkin_remind")
    assert migration.down_revision == "0346_ice_route"

    def migrate(conn):
        monkeypatch.setattr(migration, "op", Operations(MigrationContext.configure(conn)))
        conn.execute(text("CREATE SCHEMA going_checkin_migration_test"))
        conn.execute(text("SET LOCAL search_path = going_checkin_migration_test"))
        conn.execute(text("CREATE TABLE ice_session_goings (id bigint PRIMARY KEY)"))
        migration.upgrade()
        assert conn.scalar(text("SHOW lock_timeout")) == "3s"
        kind = conn.scalar(
            text(
                "SELECT data_type FROM information_schema.columns WHERE table_schema = 'going_checkin_migration_test' "
                "AND column_name = 'checkin_reminded_at'"
            )
        )
        assert kind == "timestamp with time zone"
        migration.downgrade()

    await (await db_session.connection()).run_sync(migrate)


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (600, "Через 10 минут сеанс на катке «ТЦ Замок»."),
        (570, "Через 10 минут сеанс на катке «ТЦ Замок»."),
        (300, "Через 5 минут сеанс на катке «ТЦ Замок»."),
        (120, "Через 2 минуты сеанс на катке «ТЦ Замок»."),
        (60, "Через 1 минуту сеанс на катке «ТЦ Замок»."),
        (30, "Сеанс на катке «ТЦ Замок» начнётся меньше чем через минуту."),
        (0, "Сеанс на катке «ТЦ Замок» уже начался."),
        (-60, "Сеанс на катке «ТЦ Замок» уже начался."),
    ],
)
def test_copy_uses_actual_time_until_start(seconds: int, expected: str) -> None:
    body = bridge.reminder_text(place="ТЦ Замок", starts_at=NOW + timedelta(seconds=seconds), now=NOW)
    assert body.split("\n\n")[0] == expected
    assert "Ледовом маршруте" in body and "—" not in body
    if seconds > 0:
        assert "Как приедешь, отметь визит" in body


async def test_late_going_gets_next_reminder_and_only_once(route, db_session) -> None:
    from src.application.ice_session_going import set_going

    aid = await _arena(db_session, 0)
    sid = await _insert_session(db_session, aid, starts_at=NOW + timedelta(minutes=4))
    cid, _ = await _person(db_session)
    bot = _bot()
    assert await bridge.send_checkin_reminders(db_session, bot, now=NOW) == 0
    await set_going(db_session, client_id=cid, ice_session_id=sid, going=True)
    assert await bridge.send_checkin_reminders(db_session, bot, now=NOW) == 1
    assert bot.send_message.await_args.kwargs["text"].startswith("Через 4 минуты сеанс")
    for minutes in (1, 4, 10):
        assert await bridge.send_checkin_reminders(db_session, bot, now=NOW + timedelta(minutes=minutes)) == 0
    bot.send_message.assert_awaited_once()


async def test_cancelled_going_before_session_gets_no_reminder(route, db_session) -> None:
    from src.application.ice_session_going import set_going

    _, sid, cid, tid = await _going_now(db_session, offset=timedelta(minutes=5))
    # Напоминание уже выбрано из базы, но пользователь успел отменить «Я иду».
    assert len(await bridge.due_reminders(db_session, now=NOW)) == 1
    await set_going(db_session, client_id=cid, ice_session_id=sid, going=False)
    assert await bridge.claim_reminder(db_session, account_key=tid, ice_session_id=sid, now=NOW) == []
    bot = _bot()
    for minutes in (0, 5, 10):
        assert await bridge.send_checkin_reminders(db_session, bot, now=NOW + timedelta(minutes=minutes)) == 0
    bot.send_message.assert_not_awaited()


async def test_reminders_sent_at_start_before_update_are_not_repeated(route, db_session) -> None:
    aid, sid, cid, tid = await _going_now(db_session, offset=timedelta(minutes=-3))
    await db_session.execute(
        text("UPDATE ice_session_goings SET checkin_reminded_at=:at WHERE client_id=:c AND ice_session_id=:s"),
        {"at": NOW - timedelta(minutes=3), "c": cid, "s": sid},
    )
    upcoming = await _insert_session(db_session, aid, starts_at=NOW + timedelta(minutes=8))
    await _go(db_session, cid, upcoming)
    bot = _bot()
    assert await bridge.send_checkin_reminders(db_session, bot, now=NOW) == 1
    assert bot.send_message.await_args.kwargs["text"].startswith("Через 8 минут")
    assert await bridge.send_checkin_reminders(db_session, bot, now=NOW + timedelta(minutes=8)) == 0
    assert bot.send_message.await_args.kwargs["chat_id"] == tid
