"""Mini App API конкурса Glide x JUSTSKATE.BY."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from src.api.app import app
from src.application.giveaway import reset_nick_post_limiter_for_tests
from tests.api.test_webapp_client_miniapp_integration import (
    _client_auth_headers,
    patch_client_init_auth,
)

MINSK = timezone(timedelta(hours=3))


def _tid() -> int:
    return 7_830_000_000 + (uuid.uuid4().int % 1_000_000_000)


async def _client_row(db_session, *, telegram_id: int) -> int:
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
            VALUES ('GiveApi', :tid, false)
            RETURNING id
            """
        ),
        {"tid": telegram_id},
    )
    client_id = int(r.scalar_one())
    await db_session.commit()
    return client_id


@pytest.fixture
def contest_window(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIVEAWAY_STARTS_AT", "2026-12-20T00:00:00+03:00")
    # CI has no .env, so pin the client bot name that referral links are built from.
    monkeypatch.setenv("CLIENT_BOT_USERNAME", "glideclub_bot")
    monkeypatch.setenv("GIVEAWAY_ENDS_AT", "2027-01-22T23:59:59+03:00")
    reset_nick_post_limiter_for_tests()
    yield
    reset_nick_post_limiter_for_tests()


@pytest.mark.asyncio
async def test_giveaway_page_is_served() -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        page = await client.get("/webapp/giveaway")
        js = await client.get("/webapp/giveaway.js")
        css = await client.get("/webapp/giveaway.css")
    assert page.status_code == 200
    assert "JUSTSKATE.BY" in page.text
    assert js.status_code == 200
    assert css.status_code == 200


@pytest.mark.asyncio
async def test_register_via_api(app_use_test_db, db_session, contest_window) -> None:
    tid = _tid()
    await _client_row(db_session, telegram_id=tid)
    with patch_client_init_auth(tid):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            empty = await client.get("/api/webapp/client/giveaway", headers=_client_auth_headers())
            saved = await client.post(
                "/api/webapp/client/giveaway/instagram",
                headers=_client_auth_headers(),
                json={"instagram": "https://instagram.com/Api.Fan"},
            )
    assert empty.status_code == 200
    assert empty.json()["registered"] is False
    assert saved.status_code == 200
    body = saved.json()
    assert body["registered"] is True
    assert body["instagram"] == "api.fan"
    assert body["chances"] == 1
    assert body["max_chances"] is None
    assert body["base_max_chances"] == 6
    assert body["referral"]["cap"] is None
    assert "giveaway_ref_" in (body["referral_link"] or "")


@pytest.mark.asyncio
async def test_instagram_post_rate_limit(app_use_test_db, db_session, contest_window) -> None:
    tid = _tid()
    await _client_row(db_session, telegram_id=tid)
    with patch_client_init_auth(tid):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            last_ok = None
            for i in range(5):
                last_ok = await client.post(
                    "/api/webapp/client/giveaway/instagram",
                    headers=_client_auth_headers(),
                    json={"instagram": f"rate.fan{i}"},
                )
                assert last_ok.status_code == 200
            blocked = await client.post(
                "/api/webapp/client/giveaway/instagram",
                headers=_client_auth_headers(),
                json={"instagram": "rate.fan9"},
            )
    assert blocked.status_code == 429
    assert blocked.json()["detail"] == "Слишком много попыток, подожди минуту"


@pytest.mark.asyncio
async def test_miniapp_banner_participation(app_use_test_db, db_session, contest_window) -> None:
    """Баннер на главной: без initData и для неучастника joined=false, для участника его билеты."""
    url = "/api/webapp/client/giveaway/banner"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        anon = await client.get(url)
        bad = await client.get(url, headers={"X-Telegram-Init-Data": "not-valid-init-data"})
    assert anon.status_code == 200
    assert anon.json()["visible"] is True
    assert anon.json()["joined"] is False
    assert anon.json()["tickets_count"] is None
    assert bad.status_code == 200
    assert bad.json()["joined"] is False
    assert bad.json()["tickets_count"] is None

    newcomer = _tid()
    await _client_row(db_session, telegram_id=newcomer)
    with patch_client_init_auth(newcomer):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            fresh = await client.get(url, headers=_client_auth_headers())
    assert fresh.status_code == 200
    assert fresh.json()["joined"] is False
    assert fresh.json()["tickets_count"] is None

    member = _tid()
    await _client_row(db_session, telegram_id=member)
    with patch_client_init_auth(member):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            saved = await client.post(
                "/api/webapp/client/giveaway/instagram",
                headers=_client_auth_headers(),
                json={"instagram": "banner.member" + str(member % 100000)},
            )
            assert saved.status_code == 200
    for _ in range(2):
        friend = _tid()
        friend_client = await _client_row(db_session, telegram_id=friend)
        await db_session.execute(
            text(
                """
                INSERT INTO glide_giveaway_entries (client_id, telegram_id, instagram_nick, referred_by_telegram_id)
                VALUES (:cid, :tid, :nick, :ref)
                """
            ),
            {"cid": friend_client, "tid": friend, "nick": "banner.friend" + str(friend), "ref": member},
        )
    await db_session.commit()
    with patch_client_init_auth(member):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            idea = await client.post(
                "/api/webapp/client/giveaway/idea",
                headers=_client_auth_headers(),
                json={"idea": "Добавь фильтр по цене"},
            )
            assert idea.json()["chances"] == 4
            joined = await client.get(url, headers=_client_auth_headers())
            page = await client.get("/api/webapp/client/giveaway", headers=_client_auth_headers())
    assert joined.status_code == 200
    body = joined.json()
    assert body["visible"] is True
    assert body["joined"] is True
    assert body["tickets_count"] == 4
    assert body["tickets_count"] == page.json()["chances"]


@pytest.mark.asyncio
async def test_submit_idea_requires_registration_and_limits_requests(app_use_test_db, db_session, contest_window):
    tid = _tid()
    await _client_row(db_session, telegram_id=tid)
    url = "/api/webapp/client/giveaway/idea"
    payload = {"idea": "Покажи расписание на неделю"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.post(url, json=payload)).status_code in (401, 403)
        with patch_client_init_auth(tid):
            headers = _client_auth_headers()
            assert (await client.post(url, headers=headers, json=payload)).status_code == 409
            joined = await client.post(
                "/api/webapp/client/giveaway/instagram", headers=headers, json={"instagram": "idea.api"}
            )
            assert joined.status_code == 200
            assert (await client.post(url, headers=headers, json={"idea": "ок"})).status_code == 400
            for _ in range(3):
                result = await client.post(url, headers=headers, json=payload)
                assert result.status_code == 200
                assert result.json()["chances"] == 2
                assert result.json()["tasks"]["idea"]["done"] is True
            assert (await client.post(url, headers=headers, json=payload)).status_code == 429
