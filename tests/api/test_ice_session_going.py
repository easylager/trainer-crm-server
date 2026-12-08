"""RSVP «Я иду» on a public ice session."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from src.api.app import app
from tests.api.test_webapp_client_miniapp_integration import (
    _client_auth_headers,
    patch_client_init_auth,
)


def _tid() -> int:
    return 7_810_000_000 + (uuid.uuid4().int % 2_000_000_000)


async def _client_row(db_session, *, telegram_id: int, name: str = "Going") -> int:
    await db_session.execute(
        text(
            """
            INSERT INTO client_sessions (telegram_id, state)
            VALUES (:tid, 'idle')
            ON CONFLICT (telegram_id) DO NOTHING
            """
        ),
        {"tid": telegram_id},
    )
    r = await db_session.execute(
        text(
            """
            INSERT INTO clients (first_name, telegram_id, is_sandbox)
            VALUES (:name, :tid, false)
            RETURNING id
            """
        ),
        {"tid": telegram_id, "name": name},
    )
    client_id = int(r.scalar_one())
    await db_session.commit()
    return client_id


async def _rink_and_session(db_session) -> tuple[int, int]:
    city_id = int(
        (
            await db_session.execute(
                text(
                    """
                    INSERT INTO cities (name, country, price_group, is_active, sort_order)
                    VALUES ('Going City', 'BY', 'default', true, 0)
                    RETURNING id
                    """
                )
            )
        ).scalar_one()
    )
    arena_id = int(
        (
            await db_session.execute(
                text(
                    """
                    INSERT INTO arenas (city_id, name, latitude, longitude, is_active, is_confirmed, venue_type)
                    VALUES (:cid, 'Going Rink', 53.9, 27.5, true, true, 'ice')
                    RETURNING id
                    """
                ),
                {"cid": city_id},
            )
        ).scalar_one()
    )
    start = datetime.now(timezone.utc) + timedelta(hours=3)
    end = start + timedelta(minutes=45)
    local_day = start.date()
    sid = int(
        (
            await db_session.execute(
                text(
                    """
                    INSERT INTO ice_sessions (
                        arena_id, kind, status, starts_at_utc, ends_at_utc,
                        starts_at_local, ends_at_local, local_date, schedule_basis, currency_code
                    )
                    VALUES (
                        :a, 'public_skate', 'active', :s, :e,
                        '19:15', '20:00', :d, 'live', 'BYN'
                    )
                    RETURNING id
                    """
                ),
                {"a": arena_id, "s": start, "e": end, "d": local_day},
            )
        ).scalar_one()
    )
    await db_session.commit()
    return arena_id, sid


@pytest.mark.asyncio
async def test_going_toggle_and_public_count(app_use_test_db, db_session) -> None:
    tid = _tid()
    await _client_row(db_session, telegram_id=tid)
    arena_id, sid = await _rink_and_session(db_session)

    with patch_client_init_auth(tid):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            empty = await client.get(f"/api/public/arenas/{arena_id}/going")
            assert empty.status_code == 200, empty.text
            assert empty.json()["sessions"] == {}

            post = await client.post(
                "/api/webapp/client/ice-going",
                headers=_client_auth_headers(),
                json={"session_id": sid},
            )
            assert post.status_code == 200, post.text
            body = post.json()
            assert body["me"] is True and body["count"] == 1

            mine = await client.get(
                f"/api/public/arenas/{arena_id}/going",
                headers=_client_auth_headers(),
            )
            assert mine.json()["sessions"][str(sid)] == {"count": 1, "me": True}

            guest = await client.get(f"/api/public/arenas/{arena_id}/going")
            assert guest.json()["sessions"][str(sid)] == {"count": 1, "me": False}

            delete = await client.delete(
                f"/api/webapp/client/ice-going/{sid}",
                headers=_client_auth_headers(),
            )
            assert delete.status_code == 200, delete.text
            assert delete.json()["me"] is False and delete.json()["count"] == 0


@pytest.mark.asyncio
async def test_going_missing_session_404(app_use_test_db, db_session) -> None:
    tid = _tid()
    await _client_row(db_session, telegram_id=tid)
    with patch_client_init_auth(tid):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            post = await client.post(
                "/api/webapp/client/ice-going",
                headers=_client_auth_headers(),
                json={"session_id": 9_999_999},
            )
            assert post.status_code == 404


@pytest.mark.asyncio
async def test_site_going_link_opens_bot_chat_and_marks_the_session(app_use_test_db, db_session, monkeypatch) -> None:
    """Кнопка «Я иду» на сайте — тот же вход, что колокольчик: /start в чат, не мини-апп."""
    from src.application.ice_going_bot_start import mark_going_from_bot_start
    from src.application.place_links import going_start_param

    monkeypatch.setenv("CLIENT_BOT_USERNAME", "glide_test_bot")
    monkeypatch.setenv("CLIENT_BOT_MAIN_MINI_APP", "true")
    arena_id, sid = await _rink_and_session(db_session)
    param = going_start_param(sid)
    tid = _tid()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        opened = await client.get(
            "/api/public/catalog/open-telegram",
            params={"startapp": param, "surface": "place_page", "arena_id": arena_id},
            follow_redirects=False,
        )
    assert opened.status_code == 302
    assert opened.headers["location"] == f"https://t.me/glide_test_bot?start={param}"

    reply = await mark_going_from_bot_start(
        db_session,
        telegram_id=tid,
        ice_session_id=sid,
        webapp_base_url="https://glide.by",
        telegram_username="skater",
    )
    assert reply is not None
    assert reply["text"] == (
        "Отметка есть, спасибо!\n\nТак видно, где лёд живой. Можно сразу позвать своих."
    )
    assert reply["button_text"] == "Позвать своих"
    assert reply["url"] == f"https://glide.by/webapp/arena?arena_id={arena_id}&s={sid}&share=invite"
    marked = (
        await db_session.execute(
            text(
                """
                SELECT 1 FROM ice_session_goings g
                JOIN clients c ON c.id = g.client_id
                WHERE g.ice_session_id = :sid AND c.telegram_id = :tid
                """
            ),
            {"sid": sid, "tid": tid},
        )
    ).first()
    assert marked is not None

    from src.application.ice_going_bot_start import unmark_going_from_bot_start

    cleared = await unmark_going_from_bot_start(
        db_session,
        telegram_id=tid,
        ice_session_id=sid,
        webapp_base_url="https://glide.by",
        telegram_username="skater",
    )
    assert cleared is not None
    assert cleared["text"] == "Снял отметку."
    assert cleared["url"] is None
    still = (
        await db_session.execute(
            text(
                """
                SELECT 1 FROM ice_session_goings g
                JOIN clients c ON c.id = g.client_id
                WHERE g.ice_session_id = :sid AND c.telegram_id = :tid
                """
            ),
            {"sid": sid, "tid": tid},
        )
    ).first()
    assert still is None


@pytest.mark.asyncio
async def test_ungo_opens_the_bot_chat_and_the_page_waits_for_that_token(
    app_use_test_db, db_session, monkeypatch
) -> None:
    """ungo_ — чат бота (?start=, не startapp). «Я иду» снова только после подтверждения токена."""
    from urllib.parse import parse_qs, urlparse

    from src.application.ice_going_bot_start import mark_going_from_bot_start
    from src.application.place_links import parse_going_launch

    monkeypatch.setenv("CLIENT_BOT_USERNAME", "glide_test_bot")
    monkeypatch.setenv("CLIENT_BOT_MAIN_MINI_APP", "true")
    arena_id, sid = await _rink_and_session(db_session)
    claim = "c" * 24
    token_cookie = "u" * 22
    tid = _tid()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        bare = await client.get(
            "/api/public/going-tickets/open",
            params={"session_id": sid, "action": "ungo"},
            follow_redirects=False,
        )
        assert bare.status_code == 302, bare.text
        assert f"startapp=ungo_{sid}&" in bare.headers["location"]
        assert f"ungo_{sid}_" not in bare.headers["location"]

        prefetched = await client.get(
            "/api/public/going-tickets/open",
            params={"session_id": sid, "action": "ungo"},
            cookies={"glide_going_token": token_cookie, "glide_going_key": claim},
            headers={"Sec-Purpose": "prefetch"},
            follow_redirects=False,
        )
        assert prefetched.status_code == 204
        not_minted = await client.get(
            "/api/public/going-tickets/status",
            headers={"X-Going-Token": token_cookie},
        )
        assert not_minted.json() == {"status": "absent"}

        opened = await client.get(
            "/api/public/going-tickets/open",
            params={"session_id": sid, "action": "ungo"},
            cookies={"glide_going_token": token_cookie, "glide_going_key": claim},
            follow_redirects=False,
        )
        assert opened.status_code == 302, opened.text
        hop = opened.headers["location"]
        assert "startapp=ungo_" in hop
        parsed = urlparse(hop)
        second = await client.get(f"{parsed.path}?{parsed.query}", follow_redirects=False)
        assert second.status_code == 302
        chat = second.headers["location"]
        assert chat.startswith("https://t.me/glide_test_bot?start=ungo_")
        assert "startapp=" not in chat

        waiting = await client.get(
            "/api/public/going-tickets/status",
            headers={"X-Going-Ungo": token_cookie},
        )
        assert waiting.status_code == 200
        assert waiting.json()["ungo"] == {"action": "ungo", "status": "pending"}
        assert "k=" not in opened.headers["location"]

        launch = parse_going_launch(parse_qs(urlparse(chat).query)["start"][0])
        assert launch is not None
        got_sid, token, undo = launch
        assert undo is True and got_sid == sid and token == token_cookie

        by_token = await client.get(
            "/api/public/going-tickets/status",
            headers={"X-Going-Token": token},
        )
        assert by_token.json()["status"] == "pending"
        expires_before = (
            await db_session.execute(
                text("SELECT expires_at FROM ice_going_tickets WHERE token = :token"),
                {"token": token},
            )
        ).scalar()

        reply = await mark_going_from_bot_start(
            db_session,
            telegram_id=tid,
            ice_session_id=sid,
            webapp_base_url="https://glide.by",
            going=False,
            ticket_token=token,
        )
        assert reply is not None and reply["text"] == "Снял отметку."
        expires_after = (
            await db_session.execute(
                text("SELECT expires_at FROM ice_going_tickets WHERE token = :token"),
                {"token": token},
            )
        ).scalar()
        assert expires_after == expires_before
        spent = await mark_going_from_bot_start(
            db_session,
            telegram_id=tid,
            ice_session_id=sid,
            webapp_base_url="https://glide.by",
            going=False,
            ticket_token=token,
        )
        assert spent is not None and "не действует" in spent["text"]
        expires_spent = (
            await db_session.execute(
                text("SELECT expires_at FROM ice_going_tickets WHERE token = :token"),
                {"token": token},
            )
        ).scalar()
        assert expires_spent == expires_before
        confirmed = await client.get(
            "/api/public/going-tickets/status",
            headers={"X-Going-Token": token},
        )
        assert confirmed.json() == {"action": "ungo", "status": "confirmed"}

        await db_session.execute(
            text("UPDATE ice_going_tickets SET expires_at = NOW() - INTERVAL '1 minute' WHERE token = :token"),
            {"token": token},
        )
        go_token = "g" * 22
        go_open = await client.get(
            "/api/public/going-tickets/open",
            params={"session_id": sid, "action": "go"},
            cookies={"glide_going_token": go_token, "glide_going_key": claim},
            follow_redirects=False,
        )
        assert go_open.status_code == 302
        await mark_going_from_bot_start(
            db_session,
            telegram_id=tid,
            ice_session_id=sid,
            webapp_base_url="https://glide.by",
            going=True,
            ticket_token=go_token,
        )
        other = await mark_going_from_bot_start(
            db_session,
            telegram_id=_tid(),
            ice_session_id=sid,
            webapp_base_url="https://glide.by",
            going=True,
            ticket_token=go_token,
        )
        assert other is not None and "не действует" in other["text"]
        marked_people = (
            await db_session.execute(
                text("SELECT COUNT(*) FROM ice_session_goings WHERE ice_session_id = :sid"),
                {"sid": sid},
            )
        ).scalar()
        assert int(marked_people or 0) == 1
        ungo_token = "h" * 22
        ungo_open = await client.get(
            "/api/public/going-tickets/open",
            params={"session_id": sid, "action": "ungo"},
            cookies={"glide_going_token": ungo_token, "glide_going_key": claim},
            follow_redirects=False,
        )
        assert ungo_open.status_code == 302
        both = await client.get(
            "/api/public/going-tickets/status",
            headers={"X-Going-Go": go_token, "X-Going-Ungo": ungo_token},
        )
        assert both.json()["go"]["status"] == "confirmed"
        assert both.json()["ungo"]["status"] == "pending"

        expired = await client.get(
            "/api/public/going-tickets/status",
            headers={"X-Going-Token": token},
        )
        assert expired.json()["status"] == "expired"
        refused = await mark_going_from_bot_start(
            db_session,
            telegram_id=tid,
            ice_session_id=sid,
            webapp_base_url="https://glide.by",
            going=True,
            ticket_token=token,
        )
        assert refused is not None
        assert "не действует" in refused["text"]
        limit_key = "d" * 24
        for n in range(8):
            minted = await client.get(
                "/api/public/going-tickets/open",
                params={"session_id": sid, "action": "go"},
                cookies={"glide_going_token": f"{n:02d}{'e' * 20}", "glide_going_key": limit_key},
                follow_redirects=False,
            )
            assert minted.status_code == 302, minted.text
        blocked = await client.get(
            "/api/public/going-tickets/open",
            params={"session_id": sid, "action": "go"},
            cookies={"glide_going_token": "f" * 22, "glide_going_key": limit_key},
            follow_redirects=False,
        )
        assert blocked.status_code == 429
        assert arena_id
