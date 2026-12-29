"""Ледовый маршрут: signed Mini App requests and real PostgreSQL constraints."""

import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from src.api.app import app
from src.api.middleware.http_limits import reset_http_limiters_for_tests
from src.application import ice_route, ice_route_catalog
from src.application.ice_route_catalog import RINKS, THRESHOLDS
from src.shared.config import Settings
from tests.api.test_ice_invites import _insert_session
from tests.shared.test_telegram_webapp import _build_signed_init_data

BASE = "/api/webapp/client/ice-route"
POST = BASE + "/checkin"
SUMMARY = BASE + "/summary"
NOW = datetime(2026, 12, 27, 20, 0, tzinfo=UTC)
LAT, LON = 53.82, 27.42


def _auth(user=6555555551):
    raw = _build_signed_init_data(Settings().telegram_bot_token_client, user_id=user, auth_date=int(time.time()))
    return {"X-Telegram-Init-Data": raw}


@pytest.fixture
async def client(db_session, monkeypatch):
    reset_http_limiters_for_tests()
    # Keep all 49 positions isolated from any pre-seeded local catalog.
    rinks = tuple(replace(r, city=f"Маршрут-тест {r.city}") for r in RINKS)
    monkeypatch.setattr(ice_route_catalog, "RINKS", rinks)
    monkeypatch.setattr(ice_route, "RINKS", rinks)
    monkeypatch.setattr(ice_route, "_now", lambda: NOW)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test", headers=_auth()) as http:
        yield http
    reset_http_limiters_for_tests()


async def _arena(db, index, *, slug=None, lat=LAT, lon=LON, address=None, city=None):
    rink = ice_route_catalog.RINKS[index]
    cid = await db.scalar(
        text("INSERT INTO cities (name, country) VALUES (:name, 'BY') RETURNING id"), {"name": city or rink.city}
    )
    aid = await db.scalar(
        text("""
            INSERT INTO arenas (city_id, name, address, latitude, longitude)
            VALUES (:cid, :name, :addr, :lat, :lon) RETURNING id
        """),
        {"cid": cid, "name": rink.name, "addr": address or rink.address, "lat": lat, "lon": lon},
    )
    await db.execute(
        text("""
            INSERT INTO arena_profiles (arena_id, city_id, slug, timezone)
            VALUES (:aid, :cid, :slug, 'Europe/Minsk')
        """),
        {"aid": aid, "cid": cid, "slug": slug or rink.slug or f"place-{index}"},
    )
    return aid


def _fix(aid, mode="mass", **kwargs):
    return {
        "mode": mode,
        "arena_id": aid,
        "latitude": LAT,
        "longitude": LON,
        "accuracy": 10,
        "measured_at": ice_route._now().isoformat(),
        **kwargs,
    }


async def _rinks(client):
    response = await client.get(BASE)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-store"
    return response.json()["rinks"]


async def test_requires_verified_principal(client):
    client.headers.clear()
    for path in (BASE, SUMMARY):
        assert (await client.get(path)).status_code == 401
    assert (await client.post(POST, json=_fix(123))).status_code == 401
    forged = {"X-Telegram-Init-Data": _auth()["X-Telegram-Init-Data"] + "bad"}
    assert (await client.post(POST, headers=forged, json=_fix(123))).status_code == 401


async def test_manifest_resolves_distinct_database_ids(client, db_session):
    ids = []
    for rink in RINKS:
        assert len(rink.rewards) == 5
        ids.append(await _arena(db_session, rink.id))
    rows = await _rinks(client)
    assert [r["rink_id"] for r in rows] == list(range(49))
    assert [r["arena_id"] for r in rows] == ids
    for row, rink in zip(rows, RINKS, strict=True):
        assert row["badges"] == []
        assert row["rewards"] == [
            {"threshold": t, "title": title, "file": f"badges/{rink.id:02d}/{t:02d}.svg"}
            for t, title in zip(THRESHOLDS, rink.rewards, strict=True)
        ]
    assert (await client.get(BASE, params={"arena_id": ids[7]})).json()["rinks"] == [rows[7]]
    assert (await client.get(BASE, params={"arena_id": 0})).json()["rinks"] == []
    assert all(r["sessions"] == [] and r["center"] == [LAT, LON] for r in rows)


async def test_mapping_fail_closed_and_missing_gps(client, db_session):
    aid = await _arena(db_session, 0, lat=None)
    other = await _arena(db_session, 1, city="Другой город")
    alias = await _arena(db_session, 1, slug="tts-zamok", address="Новый адрес")
    luninets = await _arena(db_session, 34, address="Красная улица 160Б")
    await _arena(db_session, 36)
    await _arena(db_session, 36)
    slot = await _insert_session(db_session, aid, starts_at=NOW)
    rows = await _rinks(client)
    assert rows[0]["center"] is None and rows[0]["sessions"][0]["session_id"] == slot
    assert rows[1]["arena_id"] == alias
    assert rows[34]["arena_id"] == luninets
    assert rows[36]["arena_id"] is None
    assert (await client.post(POST, json=_fix(other))).status_code == 404
    for mode in ("mass", "training"):
        error = await client.post(POST, json=_fix(aid, mode))
        assert error.json()["detail"] == "missing_coordinates"


async def test_live_schedule_and_user_isolation(client, db_session):
    aid = await _arena(db_session, 1)
    now = await _insert_session(db_session, aid, starts_at=NOW)
    future = await _insert_session(db_session, aid, starts_at=NOW + timedelta(hours=1), kind="open_ice")
    expired = await _insert_session(db_session, aid, starts_at=NOW - timedelta(minutes=10))
    await db_session.execute(
        text("UPDATE ice_sessions SET valid_until=:past WHERE id=:id"),
        {"past": NOW - timedelta(seconds=1), "id": expired},
    )
    for options in ({"kind": "rental"}, {"status": "cancelled"}, {"status": "superseded"}):
        await _insert_session(db_session, aid, starts_at=NOW, **options)
    ended = await _insert_session(db_session, aid, starts_at=NOW - timedelta(hours=1))
    closed = await _insert_session(db_session, aid, starts_at=NOW - timedelta(minutes=70))
    await _insert_session(db_session, aid, starts_at=NOW + timedelta(days=8))
    rows = await _rinks(client)
    assert [(s["session_id"], s["active_now"]) for s in rows[1]["sessions"]] == [
        (ended, True),
        (now, True),
        (future, False),
    ]
    assert (await client.post(POST, json=_fix(aid, session_id=closed))).status_code == 409
    for slot in (future, expired):
        assert (await client.post(POST, json=_fix(aid, session_id=slot))).status_code == 409
    first = await client.post(POST, json=_fix(aid))
    assert first.status_code == 200, first.text
    assert first.json()["session_id"] == now and first.json()["new_badge"]["file"] == "badges/01/01.svg"
    assert (await client.post(POST, json=_fix(aid, session_id=now))).status_code == 409
    other = _auth(6555555552)
    summary = (await client.get(SUMMARY, headers=other)).json()
    assert summary["rinks_unlocked"] == summary["visits"] == 0
    assert (await client.post(POST, json=_fix(aid), headers=other)).json()["visits"] == 1
    await db_session.execute(text("DELETE FROM ice_sessions WHERE id IN (:id, :ended)"), {"id": now, "ended": ended})
    assert (await client.post(POST, json=_fix(aid))).json()["detail"] == "no_active_session"
    assert (await _rinks(client))[1]["visits"] == 1


@pytest.mark.parametrize(
    "invalid",
    [
        {"accuracy": 0},
        {"accuracy": -1},
        {"accuracy": 100.01},
        {"accuracy": True},
        {"latitude": 91},
        {"longitude": -181},
        {"latitude": "NaN"},
        {"measured_at": "2026-12-27T20:00:00"},
        {"measured_at": (NOW - timedelta(seconds=61)).isoformat()},
        {"measured_at": (NOW + timedelta(seconds=61)).isoformat()},
        {"account_key": 1},
        {"visits": 20},
        {"badges": [1]},
    ],
)
async def test_rejects_invalid_fix_and_client_counters(client, db_session, invalid):
    aid = await _arena(db_session, 1)
    response = await client.post(POST, json=_fix(aid, "training", **invalid))
    assert response.status_code == 422
    assert (await _rinks(client))[1]["pending_training"] is None


async def test_accuracy_is_part_of_radius_and_both_neighbours_checked(client, db_session):
    aid = await _arena(db_session, 1)
    await _insert_session(db_session, aid, starts_at=NOW)
    # 251 m + min(60, 50) = 301 > 300
    far = await client.post(POST, json=_fix(aid, latitude=LAT + 251 / 111300, accuracy=60))
    assert far.json()["detail"] == "outside_rink"
    # 249 m + min(60, 50) = 299 <= 300 (250 m sits exactly on the edge and float rounding tips it over)
    close = await client.post(POST, json=_fix(aid, latitude=LAT + 249 / 111300, accuracy=60))
    assert close.json()["status"] == "counted"
    oval = await _arena(db_session, 5)
    main = await _arena(db_session, 11, lat=LAT + 160 / 111300)
    for other in (oval, main):
        ambiguous = await client.post(POST, json=_fix(other, "training", latitude=LAT + 75 / 111300))
        assert ambiguous.json()["detail"] == "ambiguous_arena"
    assert (await client.post(POST, json=_fix(oval, "training"))).json()["status"] == "pending"


async def test_neighbour_check_follows_radius_and_allows_indoor_accuracy(client, db_session):
    oval = await _arena(db_session, 5)
    main = await _arena(db_session, 11, lat=LAT + 143 / 111300)
    far = await client.post(POST, json=_fix(oval, "training", latitude=LAT + 2000 / 111300))
    assert far.json()["detail"] == "outside_rink"
    midway = await client.post(POST, json=_fix(main, "training", latitude=LAT + 71.5 / 111300, accuracy=80))
    assert midway.json()["detail"] == "ambiguous_arena"
    wrong = await client.post(POST, json=_fix(main, "training", latitude=LAT + 20 / 111300, accuracy=80))
    assert wrong.json()["detail"] == "ambiguous_arena"
    indoor = await client.post(POST, json=_fix(main, "training", latitude=LAT + 143 / 111300, accuracy=80))
    assert indoor.json()["status"] == "pending"


async def test_training_windows_daily_limit_and_user_isolation(client, db_session, monkeypatch):
    aid = await _arena(db_session, 2)
    other = await _arena(db_session, 4)
    start = (await client.post(POST, json=_fix(aid, "training"))).json()
    assert start["status"] == "pending"
    window = start["pending_training"]
    assert datetime.fromisoformat(window["confirm_from"]) == NOW + timedelta(minutes=30)
    assert datetime.fromisoformat(window["expires_at"]) == NOW + timedelta(minutes=180)
    assert (await _rinks(client))[2]["pending_training"] == window
    monkeypatch.setattr(ice_route, "_now", lambda: NOW + timedelta(seconds=1799))
    assert (await client.post(POST, json=_fix(aid, "training"))).json() == start
    monkeypatch.setattr(ice_route, "_now", lambda: NOW + timedelta(minutes=30))
    assert (await client.post(POST, json=_fix(other, "training"))).json()["status"] == "pending"
    second = await client.post(POST, json=_fix(aid, "training"), headers=_auth(6555555552))
    assert second.json()["status"] == "pending"
    bad = await client.post(POST, json=_fix(aid, "training", longitude=LON + 1))
    assert bad.status_code == 422
    assert (await client.post(POST, json=_fix(aid, "training"))).json()["visits"] == 1
    assert (await client.post(POST, json=_fix(aid, "training"))).status_code == 409
    assert (await _rinks(client))[2]["pending_training"] is None
    # 21:00 UTC is midnight in Minsk, still the same UTC day.
    monkeypatch.setattr(ice_route, "_now", lambda: NOW + timedelta(hours=1))
    assert (await client.post(POST, json=_fix(aid, "training"))).json()["status"] == "pending"
    monkeypatch.setattr(ice_route, "_now", lambda: NOW + timedelta(hours=4))
    assert (await client.post(POST, json=_fix(aid, "training"))).json()["visits"] == 2
    assert (await _rinks(client))[4]["pending_training"] is None
    restarted = (await client.post(POST, json=_fix(other, "training"))).json()
    assert restarted["status"] == "pending"
    assert datetime.fromisoformat(restarted["pending_training"]["started_at"]) == ice_route._now()


async def test_per_rink_milestones_and_summary(client, db_session, monkeypatch):
    aid = await _arena(db_session, 0)
    other = await _arena(db_session, 3)
    earned = []
    for n in range(1, 22):
        moment = NOW + timedelta(hours=n)
        monkeypatch.setattr(ice_route, "_now", lambda: moment)
        await _insert_session(db_session, aid, starts_at=moment)
        result = (await client.post(POST, json=_fix(aid))).json()
        assert result["visits"] == n
        if result["new_badge"]:
            assert result["new_badge"]["threshold"] == n
            earned.append(n)
    assert earned == [1, 3, 5, 10, 20]
    await _insert_session(db_session, other, starts_at=moment)
    assert (await client.post(POST, json=_fix(other))).json()["visits"] == 1
    assert (await client.get(SUMMARY)).json() == {
        "visits": 22,
        "rinks_unlocked": 2,
        "badges_unlocked": 6,
        "rinks_total": 49,
        "badges_total": 245,
        "preview": [
            {"file": "badges/03/01.svg", "visits": 1},
            {"file": "badges/00/20.svg", "visits": 21},
        ],
    }
    rows = await _rinks(client)
    assert [b["threshold"] for b in rows[0]["badges"]] == list(THRESHOLDS)
    assert [b["title"] for b in rows[0]["badges"]] == RINKS[0].rewards
    assert [b["threshold"] for b in rows[3]["badges"]] == [1]


async def test_rechecks_live_center_and_session_for_selected_arena(client, db_session):
    aid = await _arena(db_session, 1)
    other = await _arena(db_session, 3)
    slot = await _insert_session(db_session, other, starts_at=NOW)
    await _insert_session(db_session, aid, starts_at=NOW)
    assert (await client.post(POST, json=_fix(aid, session_id=slot))).status_code == 409
    await db_session.execute(text("UPDATE arenas SET latitude = :lat WHERE id=:aid"), {"lat": LAT + 1, "aid": aid})
    assert (await client.post(POST, json=_fix(aid))).json()["detail"] == "outside_rink"
    await db_session.execute(
        text("UPDATE arena_profiles SET schedule_mode='season_closed' WHERE arena_id=:aid"), {"aid": other}
    )
    assert (await _rinks(client))[3]["sessions"] == []
    assert (await client.post(POST, json=_fix(other))).status_code == 409


async def test_mass_and_training_share_progress_but_have_separate_limits(client, db_session, monkeypatch):
    aid = await _arena(db_session, 3)
    assert (await client.post(POST, json=_fix(aid, "training"))).json()["status"] == "pending"
    await _insert_session(db_session, aid, starts_at=NOW)
    first = (await client.post(POST, json=_fix(aid))).json()
    assert first["new_badge"]["threshold"] == 1
    monkeypatch.setattr(ice_route, "_now", lambda: NOW + timedelta(minutes=30))
    training = (await client.post(POST, json=_fix(aid, "training"))).json()
    assert training["visits"] == 2 and training["new_badge"] is None
    assert (await client.post(POST, json=_fix(aid))).status_code == 409
    assert (await client.post(POST, json=_fix(aid, "training"))).status_code == 409
    monkeypatch.setattr(ice_route, "_now", lambda: NOW + timedelta(minutes=60))
    await _insert_session(db_session, aid, starts_at=ice_route._now())
    assert (await client.post(POST, json=_fix(aid))).json()["new_badge"]["threshold"] == 3


async def test_address_fallback_cannot_reuse_another_rinks_profile(client, db_session):
    aid = await _arena(db_session, 1, address=RINKS[2].address)
    rows = await _rinks(client)
    assert rows[1]["arena_id"] == aid
    assert rows[2]["arena_id"] is None


async def test_clock_ahead_within_a_minute_is_accepted(client, db_session):
    aid = await _arena(db_session, 1)
    await _insert_session(db_session, aid, starts_at=NOW)
    ahead = (NOW + timedelta(seconds=30)).isoformat()
    response = await client.post(POST, json=_fix(aid, measured_at=ahead))
    assert response.status_code == 200, response.text
    assert response.json()["visits"] == 1
    too_far = (NOW + timedelta(seconds=61)).isoformat()
    rejected = await client.post(POST, json=_fix(aid, "training", measured_at=too_far))
    assert rejected.status_code == 422


async def test_existing_badge_row_is_not_awarded_twice(client, db_session):
    aid = await _arena(db_session, 1)
    await _insert_session(db_session, aid, starts_at=NOW)
    first = await client.post(POST, json=_fix(aid))
    assert first.status_code == 200, first.text
    assert first.json()["new_badge"]["threshold"] == 1
    # Визит убрали вручную, а выданный значок остался: повторный порог не должен падать.
    await db_session.execute(text("DELETE FROM ice_route_visits WHERE arena_id = :aid"), {"aid": aid})
    again = await client.post(POST, json=_fix(aid))
    assert again.status_code == 200, again.text
    assert again.json()["visits"] == 1
    assert again.json()["new_badge"] is None
    badges = await db_session.scalar(text("SELECT count(*) FROM ice_route_badges WHERE arena_id = :aid"), {"aid": aid})
    assert badges == 1


async def test_republished_mass_session_does_not_count_twice(client, db_session):
    aid = await _arena(db_session, 1)
    original = await _insert_session(db_session, aid, starts_at=NOW)
    assert (await client.post(POST, json=_fix(aid, session_id=original))).status_code == 200
    await db_session.execute(text("DELETE FROM ice_sessions WHERE id=:id"), {"id": original})
    replacement = await _insert_session(db_session, aid, starts_at=NOW)
    assert original != replacement
    duplicate = await client.post(POST, json=_fix(aid, session_id=replacement))
    assert duplicate.status_code == 409
    assert duplicate.json()["detail"] == "session_already_counted"
    assert (await client.get(SUMMARY)).json()["visits"] == 1


@pytest.mark.parametrize("accuracy", [80, 100])
async def test_indoor_accuracy_up_to_100m_is_accepted(client, db_session, accuracy):
    aid = await _arena(db_session, 1)
    await _insert_session(db_session, aid, starts_at=NOW)
    response = await client.post(POST, json=_fix(aid, accuracy=accuracy))
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "counted"


def test_accuracy_above_100m_is_poor_in_service():
    venue = ice_route_catalog.Venue(
        arena_id=1, city="Минск", address=None, slug=None, latitude=LAT, longitude=LON, timezone=None, schedule_mode=None
    )
    ice_route._check_point(venue, None, LAT, LON, 100)
    with pytest.raises(ice_route.CheckinError, match="poor_accuracy"):
        ice_route._check_point(venue, None, LAT, LON, 100.5)


async def test_large_accuracy_counts_only_up_to_50m_in_radius(client, db_session):
    aid = await _arena(db_session, 1)
    await _insert_session(db_session, aid, starts_at=NOW)
    # 251 m + min(100, 50) = 301 > 300
    far = await client.post(POST, json=_fix(aid, latitude=LAT + 251 / 111300, accuracy=100))
    assert far.json()["detail"] == "outside_rink"
    # 249 m + min(100, 50) = 299 <= 300 (250 m sits exactly on the edge and float rounding tips it over)
    close = await client.post(POST, json=_fix(aid, latitude=LAT + 249 / 111300, accuracy=100))
    assert close.json()["status"] == "counted"


@pytest.mark.parametrize("mode", ["mass", "training"])
async def test_impossible_travel_between_rinks(client, db_session, monkeypatch, mode):
    nearby = await _arena(db_session, 1)
    distant = await _arena(db_session, 2, lat=LAT - 2)
    await _insert_session(db_session, nearby, starts_at=NOW)
    assert (await client.post(POST, json=_fix(nearby, mode))).status_code == 200
    far_fix = _fix(distant, "training", latitude=LAT - 2)
    denied = await client.post(POST, json=far_fix)
    assert denied.status_code == 422
    assert denied.json()["detail"] == "impossible_travel"
    assert (await _rinks(client))[2]["pending_training"] is None
    assert (await client.post(POST, json=far_fix, headers=_auth(6555555552))).status_code == 200
    monkeypatch.setattr(ice_route, "_now", lambda: NOW + timedelta(hours=2))
    allowed = await client.post(POST, json=_fix(distant, "training", latitude=LAT - 2))
    assert allowed.json()["status"] == "pending"


async def test_unpublished_and_remapped_rink_keeps_progress(client, db_session, monkeypatch):
    aid = await _arena(db_session, 1)
    await _insert_session(db_session, aid, starts_at=NOW)
    assert (await client.post(POST, json=_fix(aid))).status_code == 200
    before = (await client.get(SUMMARY)).json()
    await db_session.execute(text("UPDATE arenas SET is_active=false WHERE id=:aid"), {"aid": aid})
    hidden = (await _rinks(client))[1]
    assert hidden["arena_id"] is None and hidden["center"] is None
    assert hidden["visits"] == 1 and hidden["badges"][0]["threshold"] == 1
    assert (await client.get(SUMMARY)).json() == before
    assert (await client.post(POST, json=_fix(aid))).status_code == 404
    replacement = await _arena(db_session, 1)
    monkeypatch.setattr(ice_route, "_now", lambda: NOW + timedelta(hours=1))
    await _insert_session(db_session, replacement, starts_at=ice_route._now())
    second = (await client.post(POST, json=_fix(replacement))).json()
    assert second["visits"] == 2 and second["new_badge"] is None
    assert (await client.get(SUMMARY)).json()["rinks_unlocked"] == 1


async def test_migration_limits_lock_wait(db_session, monkeypatch):
    from importlib import import_module

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    migration = import_module("migrations.versions.0346_ice_route")

    def migrate(conn):
        monkeypatch.setattr(migration, "op", Operations(MigrationContext.configure(conn)))
        conn.execute(text("CREATE SCHEMA ice_route_migration_test"))
        conn.execute(text("SET LOCAL search_path = ice_route_migration_test, public"))
        migration.upgrade()
        assert conn.scalar(text("SHOW lock_timeout")) == "3s"
        migration.downgrade()

    await (await db_session.connection()).run_sync(migrate)


async def test_route_marks_counted_session_and_training(client, db_session, monkeypatch):
    aid = await _arena(db_session, 1)
    slot = await _insert_session(db_session, aid, starts_at=NOW)
    later = await _insert_session(db_session, aid, starts_at=NOW + timedelta(hours=2))
    stale = await client.post(POST, json=_fix(aid, measured_at=(NOW - timedelta(seconds=61)).isoformat()))
    assert stale.json()["detail"] == "stale_location"
    assert (await client.post(POST, json=_fix(aid, session_id=slot))).status_code == 200
    await db_session.execute(text("DELETE FROM ice_sessions WHERE id=:id"), {"id": slot})
    replacement = await _insert_session(db_session, aid, starts_at=NOW)
    row = (await _rinks(client))[1]
    assert [(s["session_id"], s["counted"]) for s in row["sessions"]] == [(replacement, True), (later, False)]
    assert row["training_counted"] is False
    other = (await client.get(BASE, headers=_auth(6555555552))).json()["rinks"][1]
    assert not any(s["counted"] for s in other["sessions"])

    assert (await client.post(POST, json=_fix(aid, "training"))).json()["status"] == "pending"
    monkeypatch.setattr(ice_route, "_now", lambda: NOW + timedelta(minutes=30))
    assert (await client.post(POST, json=_fix(aid, "training"))).json()["status"] == "counted"
    assert (await _rinks(client))[1]["training_counted"] is True
    monkeypatch.setattr(ice_route, "_now", lambda: NOW + timedelta(hours=1))
    assert (await _rinks(client))[1]["training_counted"] is False


@pytest.mark.parametrize(
    ("seconds", "allowed"),
    [
        (-601, False),
        (-600, True),
        (-300, True),
        (0, True),
        (3599, True),
        (3600, True),
        (3900, True),
        (4199, True),
        (4200, False),
    ],
)
async def test_mass_checkin_window(client, db_session, monkeypatch, seconds: int, allowed: bool):
    aid = await _arena(db_session, 1)
    slot = await _insert_session(db_session, aid, starts_at=NOW)
    # Парсер ставит срок действия расписания на конец сеанса.
    await db_session.execute(text("UPDATE ice_sessions SET valid_until=ends_at_utc WHERE id=:id"), {"id": slot})
    moment = NOW + timedelta(seconds=seconds)
    monkeypatch.setattr(ice_route, "_now", lambda: moment)
    sessions = (await _rinks(client))[1]["sessions"]
    assert any(s["session_id"] == slot and s["active_now"] for s in sessions) is allowed
    if sessions:
        assert datetime.fromisoformat(sessions[0]["checkin_from"]) == NOW - timedelta(minutes=10)
        assert datetime.fromisoformat(sessions[0]["checkin_until"]) == NOW + timedelta(minutes=70)
    if allowed:
        far = await client.post(POST, json=_fix(aid, session_id=slot, latitude=LAT + 0.01))
        assert far.json()["detail"] == "outside_rink"
    response = await client.post(POST, json=_fix(aid, session_id=slot))
    if allowed:
        assert response.status_code == 200, response.text
        assert response.json()["session_id"] == slot
        repeated = await client.post(POST, json=_fix(aid, session_id=slot))
        assert repeated.json()["detail"] == "session_already_counted"
    else:
        assert response.status_code == 409
        assert response.json()["detail"] == "no_active_session"


async def test_early_checkin_requires_location_measured_in_window(client, db_session, monkeypatch):
    aid = await _arena(db_session, 1)
    slot = await _insert_session(db_session, aid, starts_at=NOW)
    opens = NOW - timedelta(minutes=10)
    monkeypatch.setattr(ice_route, "_now", lambda: opens + timedelta(seconds=5))
    stale = await client.post(
        POST, json=_fix(aid, session_id=slot, measured_at=(opens - timedelta(seconds=1)).isoformat())
    )
    assert stale.json()["detail"] == "no_active_session"
    await db_session.execute(text("UPDATE ice_sessions SET status='cancelled' WHERE id=:id"), {"id": slot})
    assert (await client.post(POST, json=_fix(aid, session_id=slot))).json()["detail"] == "no_active_session"


async def test_grace_after_end_does_not_restore_invalid_session(client, db_session, monkeypatch):
    aid = await _arena(db_session, 1)
    slot = await _insert_session(db_session, aid, starts_at=NOW)
    await db_session.execute(
        text("UPDATE ice_sessions SET valid_until=ends_at_utc - interval '1 second' WHERE id=:id"), {"id": slot}
    )
    monkeypatch.setattr(ice_route, "_now", lambda: NOW + timedelta(minutes=65))
    assert (await _rinks(client))[1]["sessions"] == []
    assert (await client.post(POST, json=_fix(aid, session_id=slot))).json()["detail"] == "no_active_session"


@pytest.mark.parametrize(("minutes", "expected"), [(55, "previous"), (60, "next"), (65, "next"), (70, "next")])
async def test_unspecified_checkin_prefers_current_session(
    client, db_session, monkeypatch, minutes: int, expected: str
):
    aid = await _arena(db_session, 1)
    previous = await _insert_session(db_session, aid, starts_at=NOW)
    following = await _insert_session(db_session, aid, starts_at=NOW + timedelta(minutes=65))
    monkeypatch.setattr(ice_route, "_now", lambda: NOW + timedelta(minutes=minutes))
    response = await client.post(POST, json=_fix(aid))
    assert response.status_code == 200, response.text
    assert response.json()["session_id"] == (previous if expected == "previous" else following)
