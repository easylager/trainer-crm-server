"""«Лёд рядом»: катки в 40 км, города до 80 км, горизонт 7 суток."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text

from src.application.city_style_b import _nearby_when, load_nearby
from tests.api.test_public_arenas import _add_future_session, _insert_arena, _insert_city, _minsk_today

_MINSK = ZoneInfo("Europe/Minsk")


def _today_morning():
    """«Сегодня» — календарь Минска, «сейчас» — утро этого дня, чтобы сеанс в 18:00 ещё был впереди."""
    today = _minsk_today()
    now = datetime(today.year, today.month, today.day, 8, 0, tzinfo=_MINSK)
    return today, now

async def _hub_city(db_session, *, name: str, lat: float, lon: float) -> tuple[int, int]:
    cid = await _insert_city(db_session, name=name)
    aid = await _insert_arena(db_session, cid, name=f"{name} каток", latitude=lat, longitude=lon)
    return cid, aid


@pytest.mark.asyncio
async def test_raubichi_shows_nearby_minsk_rinks_not_far_cities(db_session) -> None:
    """Из Раубичей — минские катки с /p/, без Солигорска/Бобруйска."""
    today, now = _today_morning()
    raub_id, raub_aid = await _hub_city(db_session, name=f"Раубичи {uuid.uuid4().hex[:5]}", lat=54.074, lon=27.717)

    minsk_id = await _insert_city(db_session, name=f"Минск {uuid.uuid4().hex[:5]}")
    close_id = await _insert_arena(db_session, minsk_id, name="Ледовый центр", latitude=53.938, longitude=27.566)
    close_slug = (
        await db_session.execute(text("SELECT slug FROM arena_profiles WHERE arena_id = :id"), {"id": close_id})
    ).scalar_one()
    await _add_future_session(db_session, close_id, days_ahead=1, starts_at_local="19:00")

    far_id = await _insert_arena(db_session, minsk_id, name="Юность", latitude=53.827, longitude=27.686)
    await _add_future_session(db_session, far_id, days_ahead=2, starts_at_local="12:00")

    sol_id = await _insert_city(db_session, name=f"Солигорск {uuid.uuid4().hex[:5]}")
    sol_aid = await _insert_arena(db_session, sol_id, name="Солигорск лёд", latitude=52.17, longitude=27.53)
    await _add_future_session(db_session, sol_aid, days_ahead=0, starts_at_local="18:00")

    await db_session.commit()

    items = await load_nearby(
        db_session,
        city_id=raub_id,
        origin=(54.074, 27.717),
        today=today,
        now=now,
    )
    assert items
    assert all(i["kind"] == "arena" for i in items)
    assert any("Ледовый" in i["name"] for i in items)
    assert all(i.get("href", "").startswith("/p/") for i in items)
    names = {i["name"] for i in items}
    assert not any("Солигорск" in n for n in names)
    assert items[0]["distance_km"] <= items[-1]["distance_km"]


@pytest.mark.asyncio
async def test_no_peers_within_80km_returns_empty(db_session) -> None:
    today, now = _today_morning()
    lonely_id, _ = await _hub_city(db_session, name=f"Остров {uuid.uuid4().hex[:5]}", lat=51.10, lon=24.10)

    far_city = await _insert_city(db_session, name=f"Далеко {uuid.uuid4().hex[:5]}")
    far_aid = await _insert_arena(db_session, far_city, name="Дальний", latitude=55.20, longitude=30.20)
    await _add_future_session(db_session, far_aid, days_ahead=1, starts_at_local="12:00")
    await db_session.commit()

    assert (
        await load_nearby(
            db_session,
            city_id=lonely_id,
            origin=(51.10, 24.10),
            today=today,
            now=now,
        )
    ) == []


@pytest.mark.asyncio
async def test_session_in_five_days_counts_within_week(db_session) -> None:
    today, now = _today_morning()
    hub_id, _ = await _hub_city(db_session, name=f"Хаб {uuid.uuid4().hex[:5]}", lat=51.10, lon=24.10)
    peer_city = await _insert_city(db_session, name=f"Сосед {uuid.uuid4().hex[:5]}")
    peer_aid = await _insert_arena(db_session, peer_city, name="Соседний каток", latitude=51.12, longitude=24.12)
    await _add_future_session(db_session, peer_aid, days_ahead=5, starts_at_local="11:00")
    await db_session.commit()

    items = await load_nearby(
        db_session,
        city_id=hub_id,
        origin=(51.10, 24.10),
        today=today,
        now=now,
    )
    assert len(items) == 1
    assert items[0]["name"] == "Соседний каток"
    assert items[0]["when"] == _nearby_when(today + timedelta(days=5), today, horizon_days=7)


@pytest.mark.asyncio
async def test_closer_rink_wins_over_farther_with_earlier_session(db_session) -> None:
    today, now = _today_morning()
    hub_id, _ = await _hub_city(db_session, name=f"Центр {uuid.uuid4().hex[:5]}", lat=51.10, lon=24.10)
    c1 = await _insert_city(db_session, name=f"А {uuid.uuid4().hex[:5]}")
    near = await _insert_arena(db_session, c1, name="Ближний", latitude=51.11, longitude=24.11)
    await _add_future_session(db_session, near, days_ahead=5, starts_at_local="10:00")

    c2 = await _insert_city(db_session, name=f"Б {uuid.uuid4().hex[:5]}")
    far = await _insert_arena(db_session, c2, name="Дальний", latitude=51.18, longitude=24.18)
    await _add_future_session(db_session, far, days_ahead=0, starts_at_local="12:00")
    await db_session.commit()

    items = await load_nearby(db_session, city_id=hub_id, origin=(51.10, 24.10), today=today, now=now)
    assert items[0]["name"] == "Ближний"


@pytest.mark.asyncio
async def test_city_card_when_no_rink_within_40km(db_session) -> None:
    """Катка ближе 40 км нет — карточка города в поясе 40–80 км."""
    today, now = _today_morning()
    hub_id, _ = await _hub_city(db_session, name=f"Полюс {uuid.uuid4().hex[:5]}", lat=48.00, lon=20.00)
    city_name = f"Пояс {uuid.uuid4().hex[:5]}"
    peer_city = await _insert_city(db_session, name=city_name)
    # ~55 км к северу: внутри 80 км и снаружи 40.
    peer = await _insert_arena(db_session, peer_city, name="Каток пояса", latitude=48.50, longitude=20.00)
    await _add_future_session(db_session, peer, days_ahead=1, starts_at_local="12:00")
    await db_session.commit()

    items = await load_nearby(db_session, city_id=hub_id, origin=(48.00, 20.00), today=today, now=now)
    assert len(items) == 1
    assert items[0]["kind"] == "city"
    assert items[0]["name"] == city_name


@pytest.mark.asyncio
async def test_rinks_without_when_label_fall_through_to_cities(db_session, monkeypatch) -> None:
    """Катки в 40 км есть в SQL, но подпись «когда» пустая — показываем город до 80 км."""
    today, now = _today_morning()
    hub_id, _ = await _hub_city(db_session, name=f"Узел {uuid.uuid4().hex[:5]}", lat=47.00, lon=19.00)
    near_city = await _insert_city(db_session, name=f"Близко {uuid.uuid4().hex[:5]}")
    near = await _insert_arena(db_session, near_city, name="Каток без подписи", latitude=47.05, longitude=19.00)
    await _add_future_session(db_session, near, days_ahead=2, starts_at_local="11:00")

    city_name = f"Дальше {uuid.uuid4().hex[:5]}"
    far_city = await _insert_city(db_session, name=city_name)
    far = await _insert_arena(db_session, far_city, name="Каток города", latitude=47.50, longitude=19.00)
    await _add_future_session(db_session, far, days_ahead=1, starts_at_local="15:00")
    await db_session.commit()

    real = _nearby_when
    tomorrow = today + timedelta(days=1)

    def only_tomorrow(day, today_arg, horizon_days=2):
        if day != tomorrow:
            return None
        return real(day, today_arg, horizon_days=horizon_days)

    monkeypatch.setattr("src.application.city_style_b._nearby_when", only_tomorrow)
    items = await load_nearby(db_session, city_id=hub_id, origin=(47.00, 19.00), today=today, now=now)
    assert [i["kind"] for i in items] == ["city"]
    assert items[0]["name"] == city_name
