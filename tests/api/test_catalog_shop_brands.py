"""Бренды магазинов: примерный ассортимент во вкладке «Магазины», карточке и поиске."""

from __future__ import annotations

import json
import uuid

import pytest
from httpx import ASGITransport, AsyncClient

from src.api.app import app
from src.application import catalog_shop_brands as brands_module
from src.application.catalog_shop_brands import (
    brands_for_shop,
    clean_brands,
    load_shop_brands,
    normalize_name,
)
from src.application.catalog_search import score_place
from src.application.catalog_shops_import import parse_shops_file
from tests.api.test_catalog_shops import _admin_create_shop
from tests.api.test_public_arenas import _insert_city


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def test_clean_brands_drops_blanks_and_duplicates() -> None:
    assert clean_brands([" Bauer ", "", "bauer", 5, "CCM"]) == ["Bauer", "CCM"]
    assert clean_brands(None) == []
    assert clean_brands("Bauer") == []


def test_load_shop_brands_reads_city_and_name(tmp_path) -> None:
    (tmp_path / "shops-test.json").write_text(
        json.dumps(
            {
                "city": "Минск",
                "shops": [
                    {"name": "Sport-Ice — Дворец спорта", "brands": ["Bauer"]},
                    {"name": "Без брендов"},
                    {"name": "Пустой список", "brands": []},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    index = load_shop_brands(tmp_path)
    assert index == {(normalize_name("Минск"), normalize_name("Sport-Ice - Дворец спорта")): ["Bauer"]}


def test_real_shop_files_have_brands_only_as_lists_and_import_still_parses() -> None:
    from pathlib import Path

    root = Path(__file__).resolve().parents[2] / "data" / "catalog"
    files = sorted(root.glob("shops-*.json"))
    assert files
    for path in files:
        parse_shops_file(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        for shop in data["shops"]:
            if "brands" in shop:
                assert isinstance(shop["brands"], list)
                assert all(isinstance(b, str) and b.strip() for b in shop["brands"])
    # Спортмастер: бренды из описания в самом файле каталога.
    assert brands_for_shop("Бобруйск", "Спортмастер") == ["Bauer", "CCM", "Fischer", "Nordway"]
    # Мастерская без проверенных брендов остаётся без строки.
    assert brands_for_shop("Минск", "Хет-Трик") == []
    assert brands_for_shop("Минск", "Нет такого магазина") == []


def test_search_matches_shop_brand() -> None:
    row = {
        "id": 1,
        "slug": "ccmshop",
        "name": "CCMshop",
        "city_id": 1,
        "city_name": "Минск",
        "venue_type": "shop",
        "address": "ул. Тестовая, 1",
        "district": "",
        "amenities": {},
        "blurb": "",
        "brands": ["Edea", "Risport"],
    }
    hit = score_place("edea", row, city_id=1)
    assert hit is not None
    assert hit["hint"].startswith("Edea")
    assert score_place("edea", {**row, "brands": []}, city_id=1) is None


def _use_index(monkeypatch, city: str, mapping: dict[str, list[str]]) -> None:
    index = {(normalize_name(city), normalize_name(name)): brands for name, brands in mapping.items()}
    monkeypatch.setattr(brands_module, "_index", lambda: index)


async def _publish_shop(db_session, shop_id: int) -> None:
    from sqlalchemy import text

    await db_session.execute(
        text("UPDATE arena_profiles SET status = 'published' WHERE arena_id = :id"), {"id": shop_id}
    )
    await db_session.commit()


async def _list_shops(city_id: int) -> dict[int, dict]:
    async with _client() as client:
        resp = await client.get("/api/public/ice/arenas", params={"city_id": city_id, "venue_type": "shop"})
    assert resp.status_code == 200, resp.text
    return {int(i["id"]): i for i in resp.json()["items"]}


def _listed(items: dict[int, dict], shop_id: int) -> dict:
    assert shop_id in items, sorted(items)
    return items[shop_id]


async def _card(shop_id: int) -> dict:
    async with _client() as client:
        resp = await client.get(f"/api/public/arenas/{shop_id}")
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _search_ids(q: str) -> tuple[set[int], dict[int, str]]:
    async with _client() as client:
        resp = await client.get("/api/public/search", params={"q": q})
    assert resp.status_code == 200, resp.text
    group = next((g for g in resp.json()["groups"] if g["type"] == "arena"), {"items": []})
    return {int(i["id"]) for i in group["items"]}, {int(i["id"]): str(i.get("hint") or "") for i in group["items"]}


@pytest.mark.asyncio
async def test_shop_list_and_card_carry_brands_and_empty_list_without_them(
    app_use_test_db, db_session, monkeypatch
) -> None:
    city = f"Брендск {uuid.uuid4().hex[:6]}"
    city_id = await _insert_city(db_session, name=city)
    await db_session.commit()
    with_brands = await _admin_create_shop(city_id, f"Фигурный {uuid.uuid4().hex[:6]}")
    without = await _admin_create_shop(city_id, f"Мастерская {uuid.uuid4().hex[:6]}")
    await _publish_shop(db_session, with_brands)
    await _publish_shop(db_session, without)
    items = await _list_shops(city_id)
    name_with = _listed(items, with_brands)["name"]
    _use_index(monkeypatch, city, {name_with: ["Edea", "Risport"]})

    items = await _list_shops(city_id)
    assert _listed(items, with_brands)["shop_brands"] == ["Edea", "Risport"]
    assert _listed(items, without)["shop_brands"] == []

    card_with = await _card(with_brands)
    card_without = await _card(without)
    assert (card_with.get("card") or card_with)["shop_brands"] == ["Edea", "Risport"]
    assert (card_without.get("card") or card_without)["shop_brands"] == []


@pytest.mark.asyncio
async def test_search_by_brand_finds_shop(app_use_test_db, db_session, monkeypatch) -> None:
    city = f"Поискбрендов {uuid.uuid4().hex[:6]}"
    city_id = await _insert_city(db_session, name=city)
    await db_session.commit()
    shop_id = await _admin_create_shop(city_id, f"Лавка {uuid.uuid4().hex[:6]}")
    await _publish_shop(db_session, shop_id)
    items = await _list_shops(city_id)
    name = _listed(items, shop_id)["name"]
    brand = f"Zzqbrand{uuid.uuid4().hex[:5]}"

    ids, _hints = await _search_ids(brand)
    assert shop_id not in ids
    _use_index(monkeypatch, city, {name: [brand]})
    ids, hints = await _search_ids(brand)
    assert shop_id in ids
    assert hints[shop_id].startswith(brand)
