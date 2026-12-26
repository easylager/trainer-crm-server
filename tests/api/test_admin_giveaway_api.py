"""Админка розыгрыша коньков: API и баннер Mini App."""

from __future__ import annotations

import time
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from src.api.app import app
from src.application.giveaway import submit_idea
from src.application.giveaway_miniapp_banner import miniapp_giveaway_banner_state
from tests.api.test_city_picks_api import patch_admin_principal
from tests.shared.test_telegram_webapp import _build_signed_init_data

URL = "/api/webapp/admin/giveaway"
TOKEN = "123456:ADMIN-TEST"
MINSK = timezone(timedelta(hours=3))


def _tid() -> int:
    return 7_840_000_000 + (uuid.uuid4().int % 1_000_000_000)


def _nick(prefix: str) -> str:
    return f"{prefix}.{uuid.uuid4().hex[:8]}"


async def _entry(
    db_session,
    *,
    nick: str,
    name: str = "Админ",
    username: str | None = None,
    story=False,
    banned=False,
    referred_by=None,
) -> tuple[int, int]:
    tid = _tid()
    await db_session.execute(
        text(
            "INSERT INTO client_sessions (telegram_id, state) VALUES (:tid, 'idle') ON CONFLICT (telegram_id) DO NOTHING"
        ),
        {"tid": tid},
    )
    cid = int(
        (
            await db_session.execute(
                text(
                    "INSERT INTO clients (first_name, telegram_id, telegram_username, is_sandbox)"
                    " VALUES (:n, :tid, :u, false) RETURNING id"
                ),
                {"n": name, "tid": tid, "u": username},
            )
        ).scalar_one()
    )
    eid = int(
        (
            await db_session.execute(
                text(
                    """
                    INSERT INTO glide_giveaway_entries
                      (client_id, telegram_id, instagram_nick, story_confirmed_at, disqualified_at, referred_by_telegram_id)
                    VALUES (:cid, :tid, :nick, :story, :banned, :ref)
                    RETURNING id
                    """
                ),
                {
                    "cid": cid,
                    "tid": tid,
                    "nick": nick,
                    "story": datetime.now(timezone.utc) if story else None,
                    "banned": datetime.now(timezone.utc) if banned else None,
                    "ref": referred_by,
                },
            )
        ).scalar_one()
    )
    await db_session.commit()
    return eid, tid


@pytest.fixture
def window(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIVEAWAY_STARTS_AT", "2026-12-20T00:00:00+03:00")
    monkeypatch.setenv("GIVEAWAY_ENDS_AT", "2099-01-22T23:59:59+03:00")
    monkeypatch.delenv("GIVEAWAY_BANNER_ENABLED", raising=False)


@pytest.fixture
def no_notify(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    sent: list[dict] = []

    async def _fake(**kw):
        sent.append(kw)

    monkeypatch.setattr("src.application.trainer_relay_delivery.send_client_plain_notification", _fake)
    return sent


@pytest.mark.asyncio
async def test_admin_giveaway_requires_admin(monkeypatch) -> None:
    monkeypatch.setattr(
        "src.api.miniapp_auth.deps.Settings",
        lambda: SimpleNamespace(telegram_bot_token_admin=TOKEN, admin_telegram_ids=[1]),
    )
    raw = _build_signed_init_data(TOKEN, user_id=999_001, auth_date=int(time.time()))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        anon = await client.get(URL)
        listing = await client.get(URL, headers={"X-Telegram-Init-Data": raw})
        reject = await client.post(f"{URL}/1/ideas/1/reject", headers={"X-Telegram-Init-Data": raw})
        story = await client.post(f"{URL}/1/story", headers={"X-Telegram-Init-Data": raw})
        csv = await client.get(f"{URL}/export.csv", headers={"X-Telegram-Init-Data": raw})
    assert anon.status_code in (401, 403)
    assert listing.status_code == 403
    assert story.status_code == 403
    assert reject.status_code == 403
    assert csv.status_code == 403


@pytest.mark.asyncio
async def test_admin_giveaway_list_search_and_filters(app_use_test_db, db_session, window) -> None:
    tag = uuid.uuid4().hex[:6]
    plain, _ = await _entry(db_session, nick=f"aa{tag}.plain", username=f"user{tag}")
    story, _ = await _entry(db_session, nick=f"bb{tag}.story", story=True)
    banned, _ = await _entry(db_session, nick=f"cc{tag}.banned", banned=True)
    with patch_admin_principal(user_id=4242):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            found = (await client.get(URL, params={"q": tag})).json()
            no_story = (await client.get(URL, params={"q": tag, "status": "no_story"})).json()
            with_story = (await client.get(URL, params={"q": tag, "status": "story"})).json()
            banned_list = (await client.get(URL, params={"q": tag, "status": "banned"})).json()
            by_username = (await client.get(URL, params={"q": "@user" + tag})).json()
            bad = await client.get(URL, params={"status": "weird"})
            page = await client.get("/webapp/admin-giveaway")
    ids = {i["id"] for i in found["items"]}
    assert ids == {plain, story, banned}
    assert [i["id"] for i in no_story["items"]] == [plain]
    assert [i["id"] for i in with_story["items"]] == [story]
    assert [i["id"] for i in banned_list["items"]] == [banned]
    assert [i["id"] for i in by_username["items"]] == [plain]
    item = next(i for i in found["items"] if i["id"] == plain)
    assert item["instagram_url"] == f"https://instagram.com/aa{tag}.plain"
    assert item["telegram_username"] == "user" + tag
    assert item["tasks"]["join"] == 1
    assert item["chances"] == 1
    assert {"participants", "tickets", "stories", "invited", "banned"} <= set(found["summary"])
    assert bad.status_code == 400
    assert page.status_code == 200 and "giveawayMiniapp" not in page.text


@pytest.mark.asyncio
async def test_admin_giveaway_idea_filter_and_summary(app_use_test_db, db_session, window, no_notify) -> None:
    tag = uuid.uuid4().hex[:6]
    plain, _ = await _entry(db_session, nick=f"aa{tag}.plain")
    active, active_tid = await _entry(db_session, nick=f"bb{tag}.idea")
    rejected, rejected_tid = await _entry(db_session, nick=f"cc{tag}.rejected")
    banned, banned_tid = await _entry(db_session, nick=f"dd{tag}.banned")
    for tid in (active_tid, rejected_tid, banned_tid):
        await submit_idea(db_session, telegram_id=tid, raw_idea="Добавьте фильтр по цене в каталог")
    # Идея подана до бана: забаненный участник в фильтр «С идеей» не попадает, как и в «Со сторис».
    await db_session.execute(
        text("UPDATE glide_giveaway_entries SET disqualified_at = now() WHERE id = :id"), {"id": banned}
    )
    await db_session.commit()
    with patch_admin_principal(user_id=4242):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            before = (await client.get(URL, params={"q": tag})).json()
            rejected_idea_id = next(i for i in before["items"] if i["id"] == rejected)["idea"]["id"]
            reject = await client.post(f"{URL}/{rejected}/ideas/{rejected_idea_id}/reject")
            assert reject.status_code == 200, reject.text
            found = (await client.get(URL, params={"q": tag, "status": "idea"})).json()
            summary_before = (await client.get(URL)).json()["summary"]
            active_idea_id = next(i for i in found["items"] if i["id"] == active)["idea"]["id"]
            reject_active = await client.post(f"{URL}/{active}/ideas/{active_idea_id}/reject")
            assert reject_active.status_code == 200, reject_active.text
            after = (await client.get(URL, params={"q": tag, "status": "idea"})).json()
            summary_after = (await client.get(URL)).json()["summary"]
    assert {plain, active, rejected, banned} <= {i["id"] for i in before["items"]}
    assert [i["id"] for i in found["items"]] == [active]
    assert found["filter"] == "idea"
    assert summary_before["ideas"] == before["summary"]["ideas"] - 1
    assert after["items"] == []
    assert summary_after["ideas"] == summary_before["ideas"] - 1


@pytest.mark.asyncio
async def test_admin_giveaway_story_toggle_and_ban(app_use_test_db, db_session, window, no_notify) -> None:
    eid, tid = await _entry(db_session, nick=_nick("tap"))
    with patch_admin_principal(user_id=4242):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            on = await client.post(f"{URL}/{eid}/story")
            again = await client.post(f"{URL}/{eid}/story")
            off = await client.post(f"{URL}/{eid}/unstory")
            ban = await client.post(f"{URL}/{eid}/ban")
            unban = await client.post(f"{URL}/{eid}/unban")
            missing = await client.post(f"{URL}/999999999/ban")
    assert on.status_code == 200, on.text
    assert on.json()["item"]["story"] is True
    assert on.json()["item"]["chances"] == 2
    assert on.json()["notified"] is True
    assert again.json()["already"] is True
    assert len(no_notify) == 1
    assert no_notify[0]["telegram_chat_id"] == tid
    assert off.json()["item"]["story"] is False
    assert ban.json()["item"]["banned"] is True
    assert unban.json()["item"]["banned"] is False
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_admin_giveaway_story_rejected_for_banned(app_use_test_db, db_session, window, no_notify) -> None:
    eid, _ = await _entry(db_session, nick=_nick("ban.story"), banned=True)
    with_story, _ = await _entry(db_session, nick=_nick("ban.unstory"), banned=True, story=True)
    with patch_admin_principal(user_id=4242):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            story = await client.post(f"{URL}/{eid}/story")
            again = await client.post(f"{URL}/{eid}/story")
            unstory = await client.post(f"{URL}/{with_story}/unstory")
            await client.post(f"{URL}/{eid}/unban")
            after_unban = await client.post(f"{URL}/{eid}/story")
            listing = await client.get(URL)
    assert story.status_code == 409, story.text
    assert "разбаньте" in story.json()["detail"]
    assert again.status_code == 409
    assert unstory.status_code == 200, unstory.text
    assert after_unban.status_code == 200, after_unban.text
    assert after_unban.json()["item"]["story"] is True
    assert len(no_notify) == 1
    assert listing.headers["cache-control"] == "no-store"


@pytest.mark.asyncio
async def test_admin_giveaway_csv(app_use_test_db, db_session, window) -> None:
    nick = _nick("csv")
    await _entry(db_session, nick=nick)
    with patch_admin_principal(user_id=4242):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get(f"{URL}/export.csv")
    assert resp.status_code == 200
    assert "text/csv" in resp.headers["content-type"]
    assert "glide-giveaway.csv" in resp.headers["content-disposition"]
    assert resp.headers["cache-control"] == "no-store"
    assert "telegram_id,instagram" in resp.text
    assert nick in resp.text


@pytest.mark.asyncio
async def test_miniapp_banner_endpoint_and_mounts(window) -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        banner = await client.get("/api/webapp/client/giveaway/banner")
        home = await client.get("/webapp/client-home")
        ice = await client.get("/webapp/ice")
        js = await client.get("/static/webapp/giveaway-miniapp-banner.js")
    assert banner.status_code == 200
    assert banner.json()["visible"] is True
    assert home.status_code == 200
    assert home.text.count('id="giveawayMiniappBannerMount"') == 1
    assert "giveaway-miniapp-banner.js" in home.text
    assert 'class="gwm-mount--home" hidden' in home.text
    assert ice.status_code == 200
    assert "giveawayMiniappBannerMount" not in ice.text
    assert "giveaway-miniapp-banner" not in ice.text
    assert js.status_code == 200


def test_miniapp_banner_state_respects_flag_and_window() -> None:
    base = {
        "giveaway_banner_enabled": True,
        "giveaway_starts_at": "2026-12-20T00:00:00+03:00",
        "giveaway_ends_at": "2027-01-22T23:59:59+03:00",
    }
    during = datetime(2026, 12, 25, 12, 0, tzinfo=MINSK)
    last_day = datetime(2027, 1, 22, 20, 0, tzinfo=MINSK)
    after = datetime(2027, 1, 23, 0, 0, tzinfo=MINSK)
    before = datetime(2026, 12, 19, 12, 0, tzinfo=MINSK)
    from src.shared.config import Settings

    assert miniapp_giveaway_banner_state(now=during, settings=Settings(**base))["visible"] is True
    assert miniapp_giveaway_banner_state(now=last_day, settings=Settings(**base))["visible"] is True
    assert miniapp_giveaway_banner_state(now=after, settings=Settings(**base))["visible"] is False
    assert miniapp_giveaway_banner_state(now=before, settings=Settings(**base))["visible"] is False
    off = Settings(**{**base, "giveaway_banner_enabled": False})
    assert miniapp_giveaway_banner_state(now=during, settings=off)["visible"] is False


@pytest.mark.asyncio
async def test_admin_reject_idea_once(app_use_test_db, db_session, window, no_notify):
    eid, tid = await _entry(db_session, nick=_nick("idea"))
    body = "Покажи <img src=x onerror=alert(1)> на карте"
    await submit_idea(db_session, telegram_id=tid, raw_idea=body)
    with patch_admin_principal(user_id=4242):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            listing = (await client.get(URL)).json()
            item = next(i for i in listing["items"] if i["id"] == eid)
            assert item["idea"]["text"] == body
            assert item["idea"]["active"] is True
            assert item["chances"] == 2
            idea_id = item["idea"]["id"]
            wrong = await client.post(f"{URL}/{eid + 1}/ideas/{idea_id}/reject")
            assert wrong.status_code == 409
            path = f"{URL}/{eid}/ideas/{idea_id}/reject"
            result = await client.post(path)
            assert result.status_code == 200
            assert result.json()["notified"] is True
            assert result.json()["item"]["chances"] == 1
            assert result.json()["item"]["idea"]["active"] is False
            assert (await client.post(path)).status_code == 409
    assert len(no_notify) == 1
    assert no_notify[0]["telegram_chat_id"] == tid
    assert "новую идею" in no_notify[0]["html_text"]
    assert "—" not in no_notify[0]["html_text"]
    assert body not in no_notify[0]["html_text"]
