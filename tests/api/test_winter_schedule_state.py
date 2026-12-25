"""Зимняя точка с действующими сеансами в основном каталоге показывается как «Есть сеансы».

Правило общее для всех точек (не только Немига) и одинаково на сайте (/c/{city}/zimoy, плитка города)
и в API /api/public/winter/... (Mini App): список, карточка, фильтр «Залит», счётчики.
"""
from __future__ import annotations

import json
import re
from datetime import timedelta

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from src.api.app import app
from src.api.deps import get_session
from src.application import winter_public
from src.application.ice_city_day import invalidate_public_city_cache
from tests.application.winter_helpers import NOW, make_point

CITY = "Тестоград"


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("SEASONAL_RINKS_ENABLED", "1")
    monkeypatch.setenv("CATALOG_ACTOR_HMAC_SECRET", "x" * 40)
    monkeypatch.setenv("YANDEX_STATIC_API_KEY", "k-test")
    monkeypatch.setenv("WEBAPP_BASE_URL", "https://glideclub.test")
    monkeypatch.setattr("src.api.routes.winter_pages._now", lambda: NOW)
    monkeypatch.setattr("src.api.routes.winter._now", lambda: NOW)
    invalidate_public_city_cache()
    yield
    invalidate_public_city_cache()


@pytest.fixture
async def client(db_session, app_use_test_db):
    async def _s():
        yield db_session

    app.dependency_overrides[get_session] = _s
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.pop(get_session, None)


async def add_session(db, aid, *, start, minutes=45, basis="live", status="active", kind="public_skate",
                      observed=None, valid_until=None):
    await db.execute(
        text("""
        INSERT INTO ice_sessions (arena_id, kind, starts_at_utc, ends_at_utc, starts_at_local,
                                  ends_at_local, local_date, currency_code, schedule_basis, status,
                                  observed_at, valid_until)
        VALUES (:aid, :kind, :start, :end, '15:00', '15:45', :day, 'BYN', :basis, :status, :observed, :valid)
        """),
        {"aid": aid, "kind": kind, "start": start, "end": start + timedelta(minutes=minutes),
         "day": start.date(), "basis": basis, "status": status,
         "observed": observed or NOW - timedelta(days=22), "valid": valid_until},
    )


async def city_id_of(db, aid):
    return int((await db.execute(text("SELECT city_id FROM arenas WHERE id=:a"), {"a": aid})).scalar_one())


def page_points(html: str) -> dict[int, dict]:
    m = re.search(r'<script type="application/json" id="w-data">(.*?)</script>', html, re.S)
    if m is None:
        return {}  # в городе нет показываемых точек
    return {int(p["id"]): p for p in json.loads(m.group(1))["points"]}


async def api_list(client, cid, **params):
    r = await client.get(f"/api/public/winter/cities/{cid}/points", params=params)
    assert r.status_code == 200
    return r.json()


@pytest.mark.asyncio
@pytest.mark.parametrize("state,source", [("waiting", "import"), ("waiting", "engine"), ("stale", "engine"),
                                          ("stale", "import")])
async def test_scheduled_point_is_open_on_site_and_in_api(on, client, db_session, state, source):
    # Сезонное расписание залито один раз больше 14 дней назад (observed_at старый), сеансы ещё впереди.
    aid = await make_point(db_session, name="Каток с расписанием", state=state, state_source=source)
    await add_session(db_session, aid, start=NOW + timedelta(days=1), observed=NOW - timedelta(days=22))
    cid = await city_id_of(db_session, aid)

    site = page_points((await client.get("/c/testograd/zimoy")).text)[aid]
    assert site["state"] == "flooded" and site["checked_by"] == "schedule"

    data = await api_list(client, cid)
    item = {int(i["id"]): i for i in data["items"]}[aid]
    assert item["state"] == "flooded" and item["checked_by"] == "schedule"
    assert data["flooded"] == 1

    only = await api_list(client, cid, flooded="true")
    assert [int(i["id"]) for i in only["items"]] == [aid]

    detail = (await client.get(f"/api/public/winter/points/{aid}")).json()
    assert detail["state"] == "flooded" and detail["checked_by"] == "schedule"

    summary = await winter_public.city_summary(db_session, cid, now=NOW)
    assert summary == {"total": 1, "flooded": 1}
    assert (await winter_public.city_summary(db_session, cid, now=NOW, include_catalog_schedule=True))["flooded"] == 1


@pytest.mark.asyncio
async def test_site_card_says_sessions_available(on, client, db_session):
    aid = await make_point(db_session, name="Каток с расписанием", state="stale", state_source="engine")
    await add_session(db_session, aid, start=NOW + timedelta(hours=3), basis="manual")
    html = (await client.get("/c/testograd/zimoy")).text
    assert "Есть сеансы" in html
    assert "ждём первую заливку" not in html


@pytest.mark.asyncio
async def test_session_in_progress_counts(on, client, db_session):
    aid = await make_point(db_session, name="Идёт сеанс", state="waiting")
    await add_session(db_session, aid, start=NOW - timedelta(minutes=20))
    cid = await city_id_of(db_session, aid)
    assert {int(i["id"]): i for i in (await api_list(client, cid))["items"]}[aid]["state"] == "flooded"


@pytest.mark.asyncio
async def test_hidden_point_stays_hidden_when_city_has_other_points(on, client, db_session):
    hidden = await make_point(db_session, name="Скрытая", state="hidden", state_source="admin")
    await add_session(db_session, hidden, start=NOW + timedelta(days=1))
    other = await make_point(db_session, name="Соседняя", state="waiting")
    cid = await city_id_of(db_session, hidden)
    site = page_points((await client.get("/c/testograd/zimoy")).text)
    api_items = {int(i["id"]): i for i in (await api_list(client, cid))["items"]}
    assert hidden not in site and hidden not in api_items and other in site
    assert (await winter_public.city_summary(db_session, cid, now=NOW)) == {"total": 1, "flooded": 0}


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["closed", "hidden"])
async def test_explicit_closed_or_hidden_wins(on, client, db_session, state):
    aid = await make_point(db_session, name="Решение админа", state=state, state_source="admin")
    await add_session(db_session, aid, start=NOW + timedelta(days=1))
    cid = await city_id_of(db_session, aid)
    site = page_points((await client.get("/c/testograd/zimoy")).text)
    api_items = {int(i["id"]): i for i in (await api_list(client, cid))["items"]}
    detail = await winter_public.get_point(db_session, aid, now=NOW)
    if state == "hidden":
        assert aid not in site and aid not in api_items
    else:
        assert site[aid]["state"] == "closed" and api_items[aid]["state"] == "closed"
        assert detail["state"] == "closed"
    assert (await winter_public.city_summary(db_session, cid, now=NOW))["flooded"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["waiting", "stale"])
async def test_projected_session_within_week_counts(on, client, db_session, state):
    # Гомельские катки публикуют обычную сетку (projected): она тоже значит, что каток работает.
    aid = await make_point(db_session, name="Обычная сетка", state=state, state_source="engine")
    await add_session(db_session, aid, start=NOW + timedelta(days=1), basis="projected")
    cid = await city_id_of(db_session, aid)
    assert page_points((await client.get("/c/testograd/zimoy")).text)[aid]["state"] == "flooded"
    data = await api_list(client, cid)
    assert {int(i["id"]): i for i in data["items"]}[aid]["state"] == "flooded" and data["flooded"] == 1
    assert (await winter_public.get_point(db_session, aid, now=NOW))["state"] == "flooded"
    assert (await winter_public.city_summary(db_session, cid, now=NOW))["flooded"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["expired", "far"])
async def test_projected_session_outside_window_keeps_state(on, client, db_session, case):
    aid = await make_point(db_session, name="Сетка вне окна", state="stale", state_source="engine")
    start = NOW - timedelta(hours=3) if case == "expired" else NOW + timedelta(days=8)
    await add_session(db_session, aid, start=start, basis="projected")
    cid = await city_id_of(db_session, aid)
    assert page_points((await client.get("/c/testograd/zimoy")).text)[aid]["state"] == "stale"
    assert {int(i["id"]): i for i in (await api_list(client, cid))["items"]}[aid]["state"] == "stale"


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["expired", "far", "cancelled", "valid_until_passed"])
async def test_no_usable_session_keeps_state(on, client, db_session, case):
    aid = await make_point(db_session, name="Без сеансов", state="stale", state_source="engine")
    if case == "expired":
        await add_session(db_session, aid, start=NOW - timedelta(hours=3))
    elif case == "far":
        await add_session(db_session, aid, start=NOW + timedelta(days=8))
    elif case == "cancelled":
        await add_session(db_session, aid, start=NOW + timedelta(days=1), status="cancelled")
    else:
        await add_session(db_session, aid, start=NOW + timedelta(days=1), valid_until=NOW - timedelta(days=1))
    cid = await city_id_of(db_session, aid)
    assert page_points((await client.get("/c/testograd/zimoy")).text)[aid]["state"] == "stale"
    assert {int(i["id"]): i for i in (await api_list(client, cid))["items"]}[aid]["state"] == "stale"
    assert (await winter_public.get_point(db_session, aid, now=NOW))["state"] == "stale"
    assert (await winter_public.city_summary(db_session, cid, now=NOW))["flooded"] == 0


@pytest.mark.asyncio
async def test_counts_agree_across_surfaces(on, client, db_session):
    scheduled = await make_point(db_session, name="С сеансами", state="stale", state_source="engine")
    await add_session(db_session, scheduled, start=NOW + timedelta(days=2))
    flooded = await make_point(db_session, name="Залит", state="flooded", state_source="admin")
    waiting = await make_point(db_session, name="Ждём", state="waiting")
    closed = await make_point(db_session, name="Закрыт", state="closed", state_source="admin")
    await add_session(db_session, closed, start=NOW + timedelta(days=2))
    cid = await city_id_of(db_session, scheduled)

    site = page_points((await client.get("/c/testograd/zimoy")).text)
    data = await api_list(client, cid)
    api = {int(i["id"]): i for i in data["items"]}
    assert {k: v["state"] for k, v in site.items()} == {k: v["state"] for k, v in api.items()}
    assert site[scheduled]["state"] == "flooded" and site[flooded]["state"] == "flooded"
    assert site[waiting]["state"] == "waiting" and site[closed]["state"] == "closed"
    assert data["flooded"] == 2
    assert (await winter_public.city_summary(db_session, cid, now=NOW))["flooded"] == 2
    only = await api_list(client, cid, flooded="true")
    assert sorted(int(i["id"]) for i in only["items"]) == sorted([scheduled, flooded])

