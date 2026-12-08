"""TASK-146: публичная страница места — главный вирусный артефакт каталога."""

from __future__ import annotations

import io
import json
import re
import threading
import uuid
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image
from sqlalchemy import text

from src.api.app import app
from src.application.ice_city_day import city_slug
from src.infrastructure.db.models import SUBSCRIPTION_TIER_ONLINE
from tests.api.test_public_arenas import (
    _add_future_session,
    _create_active_trainer_via_api,
    _ensure_trainer_subscription_tier,
    _insert_arena,
    _insert_city,
)
from tests.api.public_page_view_beacon import post_catalog_page_view
from tests.db_catalog_helpers import require_seed_service_id


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _place(db_session, *, name: str | None = None, venue_type: str = "ice", **profile):
    city_name = f"Плейсск {uuid.uuid4().hex[:6]}"
    city_id = await _insert_city(db_session, name=city_name)
    arena_name = name or f"Ледовая арена {uuid.uuid4().hex[:6]}"
    arena_id = await _insert_arena(
        db_session, city_id, name=arena_name, phone="+375 29 111-22-33", district="Фрунзенский"
    )
    await db_session.execute(
        text("UPDATE arenas SET venue_type = :vt WHERE id = :id"), {"vt": venue_type, "id": arena_id}
    )
    if profile:
        sets = ", ".join(
            f"{k} = CAST(:{k} AS jsonb)" if k in ("amenities", "opening_hours") else f"{k} = :{k}" for k in profile
        )
        params = {k: (json.dumps(v) if k in ("amenities", "opening_hours") else v) for k, v in profile.items()}
        params["id"] = arena_id
        await db_session.execute(text(f"UPDATE arena_profiles SET {sets} WHERE arena_id = :id"), params)
    slug = (
        await db_session.execute(text("SELECT slug FROM arena_profiles WHERE arena_id = :id"), {"id": arena_id})
    ).scalar_one()
    await db_session.commit()
    return {
        "city_id": city_id,
        "city_name": city_name,
        "arena_id": arena_id,
        "name": arena_name,
        "path": f"/p/{city_slug(city_name)}/{slug}",
    }


def _meta(html: str, prop: str) -> str:
    m = re.search(rf'<meta (?:property|name)="{re.escape(prop)}" content="([^"]*)"', html)
    assert m, f"no meta {prop}"
    return m.group(1)


def _json_ld(html: str) -> dict:
    m = re.search(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)
    assert m
    return json.loads(m.group(1))


@pytest.mark.asyncio
async def test_place_page_opens_without_auth_and_is_a_complete_answer(app_use_test_db, db_session) -> None:
    place = await _place(db_session)
    await _add_future_session(db_session, place["arena_id"], days_ahead=1, starts_at_local="19:30")
    await db_session.commit()

    async with _client() as client:
        resp = await client.get(place["path"])
    assert resp.status_code == 200, resp.text
    assert resp.headers["cache-control"] == "private, max-age=30, stale-while-revalidate=300"
    html = resp.text
    assert place["name"] in _meta(html, "og:title")
    assert "Массовое катание" in _meta(html, "og:title")
    assert _meta(html, "og:image").endswith(place["path"] + "/og.png")
    # Telegram предпочитает twitter:* и показывает незаполненный плейсхолдер вместо og:title.
    assert _meta(html, "twitter:title") == _meta(html, "og:title")
    assert _meta(html, "twitter:description") == _meta(html, "og:description")
    assert _meta(html, "twitter:image") == _meta(html, "og:image")
    assert "__TWITTER_" not in html and "__OG_IMAGE_ALT__" not in html
    assert _meta(html, "robots") == "index, follow"
    assert "19:30" in html and "8,50 BYN" in html
    assert "сегодня" not in _meta(html, "og:description").lower()
    assert "завтра" not in _meta(html, "og:description").lower()
    # TASK-252: мессенджеры под выбранным билетом, не блок «Позвать друзей».
    assert "place-share-fallback" in html
    assert "https://t.me/share/url?url=" in html
    assert "https://wa.me/?text=" in html
    assert "viber://forward?text=" in html
    assert "Позвать друзей" not in html
    assert "b-invite" not in html
    assert 'id="placeShareBtn"' in html
    assert "mini-app-share-sheet.js" in html
    ld = _json_ld(html)
    assert ld["@type"] == "IceRink"
    assert ld["telephone"] == "+375 29 111-22-33"
    assert ld["event"][0]["offers"]["price"] == "8.50"
    ev0 = ld["event"][0]
    assert ev0.get("description")
    assert ev0.get("image")
    assert ev0["organizer"]["name"] == place["name"]
    assert ev0["performer"]["name"] == place["name"]
    # Организатор — страница катка, не noindex-вариант сеанса.
    assert "?s=" in ev0["url"] and "?s=" not in ev0["organizer"]["url"]
    assert ev0["eventStatus"] == "https://schema.org/EventScheduled"
    assert "schema.org/InStock" in ev0["offers"]["availability"]


@pytest.mark.asyncio
async def test_share_src_is_tracked_and_noindex_without_changing_canonical(
    app_use_test_db, db_session, monkeypatch
) -> None:
    monkeypatch.setenv("CATALOG_ACTOR_HMAC_SECRET", "test-catalog-actor-secret-0123456789abcdef")
    place = await _place(db_session)
    await db_session.commit()
    async with _client() as client:
        resp = await client.get(place["path"], params={"src": "wa", "garbage": "x"})
        bad = await client.get(place["path"], params={"src": "evil"})
        variants = [
            await client.get(place["path"], params=params)
            for params in ({"when": "any"}, {"s": "unavailable"})
        ]
        beacon = await post_catalog_page_view(
            client,
            surface="place_page",
            path=place["path"],
            city_id=place["city_id"],
            arena_id=place["arena_id"],
            extra_params={"src": "wa"},
            headers={"User-Agent": "Mozilla/5.0 Task146ShareSrc"},
        )
        assert beacon.status_code == 204
    assert _meta(resp.text, "robots") == "noindex, follow"
    assert re.search(rf'<link rel="canonical" href="[^"]*{re.escape(place["path"])}"', resp.text)
    assert "src=wa" in _meta(resp.text, "og:url")
    assert "src=" not in _meta(resp.text, "og:image")
    assert _meta(bad.text, "robots") == "index, follow"
    for variant in variants:
        assert variant.status_code == 200
        assert _meta(variant.text, "robots") == "noindex, follow"
        assert re.search(rf'<link rel="canonical" href="[^"]*{re.escape(place["path"])}"', variant.text)
    row = (
        await db_session.execute(
            text(
                "SELECT payload FROM catalog_consumer_events "
                "WHERE kind = 'public_page_view' AND arena_id = :aid AND payload->>'src' IS NOT NULL ORDER BY id DESC LIMIT 1"
            ),
            {"aid": place["arena_id"]},
        )
    ).scalar_one()
    assert row["src"] == "wa" and "s" not in row


@pytest.mark.asyncio
async def test_slot_link_puts_that_session_first_and_out_of_index(app_use_test_db, db_session, monkeypatch) -> None:
    monkeypatch.setenv("CLIENT_BOT_USERNAME", "glide_bot")
    monkeypatch.setenv("CLIENT_MINI_APP_SHORT_NAME", "")
    monkeypatch.setenv("CLIENT_BOT_MAIN_MINI_APP", "true")
    place = await _place(db_session)
    sid = await _add_future_session(db_session, place["arena_id"], days_ahead=2, starts_at_local="20:30")
    await db_session.commit()

    async with _client() as client:
        resp = await client.get(place["path"], params={"s": sid})
        invite = await client.get(place["path"], params={"s": sid, "i": "1"})
    html = resp.text
    assert 'id="plan"' in html and "Выбранный сеанс" in html
    assert _meta(html, "og:title").endswith("20:30 · " + place["name"])
    assert "сегодня" not in _meta(html, "og:title").lower()
    assert "завтра" not in _meta(html, "og:description").lower()
    assert f"startapp=arena_{place['arena_id']}_s_{sid}" in html
    assert _meta(html, "robots") == "noindex, follow"
    assert f"/session/{sid}/og.png" in _meta(html, "og:image")
    assert f"?s={sid}" in _meta(html, "og:url")
    # Канонический адрес — без параметров: в поиске одна страница на место.
    assert re.search(rf'<link rel="canonical" href="[^"]*{re.escape(place["path"])}"', html)

    ihtml = invite.text
    assert _meta(ihtml, "og:title").startswith("Погнали кататься?")
    assert "Тебя зовут кататься" in ihtml
    assert f"/session/{sid}/og.png?i=1" in _meta(ihtml, "og:image")


@pytest.mark.asyncio
async def test_place_page_shows_learn_block_for_arena_trainers(
    app_use_test_db, db_session, monkeypatch
) -> None:
    monkeypatch.setenv("CLIENT_BOT_USERNAME", "glide_bot")
    monkeypatch.setenv("CLIENT_BOT_MAIN_MINI_APP", "true")
    place = await _place(db_session)
    sid = await require_seed_service_id(db_session)
    async with _client() as client:
        tid = await _create_active_trainer_via_api(
            client,
            db_session,
            city_id=place["city_id"],
            service_ids=[sid],
            arena_ids=[place["arena_id"]],
            first_name="Александр",
            last_name="Гаевский",
        )
        await _ensure_trainer_subscription_tier(db_session, tid, SUBSCRIPTION_TIER_ONLINE)
        await db_session.commit()
        resp = await client.get(place["path"])
    assert resp.status_code == 200, resp.text
    html = resp.text
    trainers = re.search(r'<section class="b-sec b-sec--place" id="trainers">(.*?)</section>', html, re.S)
    assert trainers, "нет раздела «Тренеры»"
    block = trainers.group(1)
    assert "Александр Гаевский" in block
    assert f'href="/t/{tid}-' in block and f"?via=p{place['arena_id']}" in block
    assert f'href="/c/{city_slug(place["city_name"])}/trenery?arena={place["arena_id"]}"' in block
    assert "Санкт-Петербург/ЛО" not in block
    assert "startapp=" not in block and "t.me" not in block
    assert 'id="learn"' not in html


@pytest.mark.asyncio
async def test_link_to_a_past_session_says_so_and_shows_whats_next(app_use_test_db, db_session) -> None:
    place = await _place(db_session)
    await _add_future_session(db_session, place["arena_id"], days_ahead=1, starts_at_local="18:00")
    await db_session.commit()
    async with _client() as client:
        resp = await client.get(place["path"], params={"s": "999999999"})
    assert resp.status_code == 200
    assert "Сеанса из ссылки уже нет в расписании" in resp.text
    assert "Массовое катание" in _meta(resp.text, "og:title")
    # «Сегодня/Завтра» считается по Минску, а фикстура — по дате контейнера; проверяем суть.
    assert re.search(r"Ближайший — [^<]*, 18:00", resp.text)


@pytest.mark.asyncio
async def test_id_link_and_wrong_city_redirect_to_canonical(app_use_test_db, db_session) -> None:
    place = await _place(db_session)
    async with _client() as client:
        by_id = await client.get(f"/p/{place['arena_id']}?s=5")
        by_city_id = await client.get(place["path"].replace(city_slug(place["city_name"]), str(place["city_id"])))
    assert by_id.status_code == 301
    assert by_id.headers["location"] == place["path"] + "?s=5"
    assert by_city_id.status_code == 301
    assert by_city_id.headers["location"] == place["path"]


@pytest.mark.asyncio
async def test_unknown_place_is_a_friendly_404(app_use_test_db, db_session) -> None:
    place = await _place(db_session)
    async with _client() as client:
        resp = await client.get(place["path"] + "-nope")
        img = await client.get(place["path"] + "-nope/og.png")
        archived_slug = place["path"]
        await db_session.execute(
            text("UPDATE arena_profiles SET status = 'archived' WHERE arena_id = :id"), {"id": place["arena_id"]}
        )
        await db_session.commit()
        archived = await client.get(archived_slug)
    assert resp.status_code == 404
    assert "Этого места больше нет в каталоге" in resp.text
    assert img.status_code == 404
    assert archived.status_code == 404


@pytest.mark.asyncio
async def test_og_and_story_images_are_real_pngs(app_use_test_db, db_session) -> None:
    place = await _place(db_session)
    sid = await _add_future_session(db_session, place["arena_id"], days_ahead=1)
    await db_session.commit()
    async with _client() as client:
        og = await client.get(place["path"] + "/og.png", params={"s": sid})
        story = await client.get(place["path"] + f"/session/{sid}/story.png", params={"i": "1"})
    assert og.status_code == 200 and og.headers["content-type"] == "image/png"
    assert Image.open(io.BytesIO(og.content)).size == (1200, 630)
    assert Image.open(io.BytesIO(story.content)).size == (1080, 1920)
    assert "max-age=300" in og.headers.get("cache-control", "")
    assert "no-store" not in og.headers.get("cache-control", "")


@pytest.mark.asyncio
async def test_story_image_changes_with_session_not_next_slot(app_use_test_db, db_session) -> None:
    """Telegram кэшировал /story.png без учёта ?s= — на картинке был next_slot, в тексте focus."""
    place = await _place(db_session)
    await _add_future_session(db_session, place["arena_id"], days_ahead=0, starts_at_local="10:15")
    sid_late = await _add_future_session(db_session, place["arena_id"], days_ahead=3, starts_at_local="17:15")
    await db_session.commit()
    async with _client() as client:
        generic = await client.get(place["path"] + "/story.png", params={"i": "1"})
        focused = await client.get(place["path"] + f"/session/{sid_late}/story.png", params={"i": "1"})
        share = await client.get(
            f"/api/public/arenas/{place['arena_id']}/share",
            params={"session_id": sid_late, "invite": "true", "record": "false"},
        )
    assert generic.status_code == 200 and focused.status_code == 200
    assert generic.content != focused.content
    assert share.json()["story_image_url"].endswith(f"/session/{sid_late}/story.png?i=1&d=2")
    # invite=true: share_body — короткий вопрос; время сеанса — в place_share_text.
    assert "17:15" in share.json()["place_share_text"]


@pytest.mark.asyncio
async def test_place_image_rendering_runs_off_event_loop_thread(monkeypatch) -> None:
    from src.api.routes import public_place_page

    event_loop_thread_id = threading.get_ident()
    render_thread_ids = []

    async def resolve(*args, **kwargs):
        return {"name": "Минск"}, 1

    async def load_view(*args, **kwargs):
        return {"card": {"city_name": "Минск", "slug": "test-arena"}}

    def render(*args, **kwargs) -> bytes:
        render_thread_ids.append(threading.get_ident())
        return b"png"

    monkeypatch.setattr(public_place_page, "_resolve", resolve)
    monkeypatch.setattr(public_place_page, "load_place_view", load_view)
    monkeypatch.setattr(public_place_page, "render_place_card", render)
    response = await public_place_page._image(None, "minsk", "test-arena", None, None, story=False)

    assert response.status_code == 200
    assert response.body == b"png"
    assert render_thread_ids
    assert render_thread_ids[0] != event_loop_thread_id


@pytest.mark.asyncio
async def test_place_og_survives_matches_by_day_date_keys(monkeypatch) -> None:
    """Регресс: арена с матчами (matches_by_day[date]) не должна валить cache_key / og.png."""
    from datetime import date, datetime, timezone

    from src.api.routes import public_place_page
    from src.application import png_render_cache as pc

    pc.reset_png_cache_for_tests()

    async def resolve(*args, **kwargs):
        return {"name": "Гомель"}, 33

    async def load_view(*args, **kwargs):
        return {
            "card": {
                "city_name": "Гомель",
                "slug": "gomel-lds",
                "name": "Гомельский ледовый дворец спорта",
                "venue_type": "ice",
                "venue_noun": "Каток",
            },
            "today": date(2026, 11, 26),
            "now": datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc),
            "matches": [{"id": 1}],
            "matches_by_day": {date(2026, 11, 27): [{"id": 1}]},
            "trainers": [],
            "days": [],
            "ohm_days": [],
            "figure_days": [],
            "family_days": [],
            "focus": None,
            "focus_missing": False,
            "next_slot": None,
            "session_count": 0,
            "schedule_note": "",
            "alternatives": [],
        }

    monkeypatch.setattr(public_place_page, "_resolve", resolve)
    monkeypatch.setattr(public_place_page, "load_place_view", load_view)
    response = await public_place_page._image(None, "gomel", "gomel-lds", None, "1", story=False)

    assert response.status_code == 200
    assert response.media_type == "image/png"
    assert response.body[:8] == b"\x89PNG\r\n\x1a\n"


@pytest.mark.asyncio
async def test_selection_image_rendering_runs_off_event_loop_thread(monkeypatch) -> None:
    from src.api.routes import public_place_page
    from src.application import place_card_image

    event_loop_thread_id = threading.get_ident()
    render_thread_ids = []

    async def resolve_city(*args, **kwargs):
        return {"name": "Минск"}

    async def load_view(*args, **kwargs):
        return {"places": []}

    def render(*args, **kwargs) -> bytes:
        render_thread_ids.append(threading.get_ident())
        return b"png"

    monkeypatch.setattr(public_place_page, "resolve_city_by_ref", resolve_city)
    monkeypatch.setattr(place_card_image, "render_selection_card", render)
    monkeypatch.setattr("src.application.selection_page.load_selection_view", load_view)
    response = await public_place_page._selection_image(None, "minsk", None, None, story=False)

    assert response.status_code == 200
    assert response.body == b"png"
    assert render_thread_ids
    assert render_thread_ids[0] != event_loop_thread_id


@pytest.mark.asyncio
async def test_place_page_style_b_about_focus_and_day_fragments(app_use_test_db, db_session) -> None:
    blurb = "Крытый каток с массовым катанием в центре города."
    place = await _place(db_session, short_description=blurb)
    await db_session.execute(
        text("UPDATE arenas SET address = :addr WHERE id = :id"),
        {"addr": "пр. Независимости, 25", "id": place["arena_id"]},
    )
    session_id = await _add_future_session(db_session, place["arena_id"], days_ahead=1, starts_at_local="9:00")
    await db_session.commit()

    async with _client() as client:
        resp = await client.get(place["path"], params={"s": session_id})

    assert resp.status_code == 200, resp.text
    html = resp.text
    assert blurb in html
    plan = html.split('id="plan"', 1)[1].split("</section>", 1)[0]
    assert "b-plan__where" not in plan
    assert "пр. Независимости, 25" in html
    assert re.search(
        r'<a class="b-day[^"]*" id="d-\d{4}-\d{2}-\d{2}" href="#d-\d{4}-\d{2}-\d{2}"[^>]*>'
        r".*?</a>\s*<div class=\"b-daypane\">",
        html,
        re.S,
    )
    assert "#schedule:has(#d-" not in html
    assert "b-sched-day" not in html
    css = (Path(__file__).resolve().parents[2] / "static/share/style-b.css").read_text()
    sched = css.split(".b-sched {", 1)[1].split("}", 1)[0]
    assert "flex-wrap" not in sched
    assert "overflow-x: auto" in sched
    assert "grid-auto-flow: column" in sched
    # Этаж цен прячется, пока видна карточка слота с теми же ценами.
    assert "body:has(#plan:not([hidden]) .b-plan__prices:not([hidden])) .b-prices" in css
    plan_time = re.search(r'<span class="b-plan__time">([^<]+)</span>', html)
    assert plan_time and plan_time.group(1).startswith("9:00")


@pytest.mark.asyncio
async def test_place_page_zovi_entry_link(app_use_test_db, db_session) -> None:
    rink = await _place(db_session)
    early = await _add_future_session(db_session, rink["arena_id"], days_ahead=1, starts_at_local="10:00")
    later = await _add_future_session(db_session, rink["arena_id"], days_ahead=2, starts_at_local="21:00")
    empty = await _place(db_session)
    shop = await _place(
        db_session,
        venue_type="shop",
        amenities={"retail": True},
        opening_hours={"daily": {"open": "10:00", "close": "20:00"}},
    )
    await db_session.commit()

    async with _client() as client:
        focused = await client.get(rink["path"], params={"s": later})
        nearest = await client.get(rink["path"])
        bare = await client.get(empty["path"])
        store = await client.get(shop["path"])

    assert focused.status_code == 200, focused.text
    assert f"/zovi?s={later}&amp;via=place" in focused.text
    assert f"/zovi?s={early}&amp;via=place" not in focused.text
    assert f"/zovi?s={early}&amp;via=place" in nearest.text
    assert f"/zovi?s={later}&amp;via=place" not in nearest.text
    assert "Позвать открыткой" not in bare.text
    assert "/zovi?" not in bare.text
    assert "Позвать открыткой" not in store.text
    assert "/zovi?" not in store.text


@pytest.mark.asyncio
async def test_shop_page_shows_services_not_a_schedule(app_use_test_db, db_session) -> None:
    place = await _place(
        db_session,
        name=f"Коньки и Точка {uuid.uuid4().hex[:4]}",
        venue_type="shop",
        amenities={"retail": True, "skate_sharpening": True, "repair": False},
        opening_hours={"daily": {"open": "10:00", "close": "20:00"}},
    )
    async with _client() as client:
        resp = await client.get(place["path"])
    html = resp.text
    assert resp.status_code == 200
    assert "Что здесь можно сделать" in html
    assert "Розница" in html and "Заточка" in html
    assert "Ремонт" not in html, "repair=false — известно, что нет; плитку не рисуем"
    assert "Массовое катание" not in html
    assert "розница, заточка" in _meta(html, "og:title")
    assert "10:00–20:00" in html
    assert _json_ld(html)["@type"] == "SportingGoodsStore"
    assert _json_ld(html)["openingHours"] == "Mo-Su 10:00-20:00"


@pytest.mark.asyncio
async def test_out_of_season_rink_says_when_it_opens(app_use_test_db, db_session) -> None:
    from datetime import date

    month = date.today().month
    start = (month % 12) + 1  # следующий месяц
    end = start  # сезон — один месяц, и это не текущий
    place = await _place(db_session, season_start_month=start, season_end_month=end)
    async with _client() as client:
        resp = await client.get(place["path"])
    assert "Сезон закрыт · откроется в" in resp.text
    assert "Массовое катание</h2>" not in resp.text


@pytest.mark.asyncio
async def test_hostile_name_is_escaped_everywhere(app_use_test_db, db_session) -> None:
    place = await _place(db_session, name='Каток </script><script>alert(1)</script> "x"')
    async with _client() as client:
        resp = await client.get(place["path"])
    assert resp.status_code == 200
    assert "<script>alert(1)</script>" not in resp.text
    _json_ld(resp.text)  # JSON-LD остаётся валидным JSON


@pytest.mark.asyncio
async def test_share_api_points_at_the_page_and_counts_the_click(app_use_test_db, db_session) -> None:
    place = await _place(db_session)
    sid = await _add_future_session(db_session, place["arena_id"], days_ahead=1, starts_at_local="20:30")
    await db_session.commit()
    async with _client() as client:
        resp = await client.get(
            f"/api/public/arenas/{place['arena_id']}/share",
            params={"session_id": sid, "invite": "true", "share_context": "arena_card"},
        )
        missing = await client.get("/api/public/arenas/999999999/share")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["share_url"].endswith(f"{place['path']}?s={sid}&i=1")
    assert body["place_share_url"].endswith(f"{place['path']}?s={sid}")
    assert body["share_text"].startswith(body["share_url"])
    assert body["share_body"] == "Погнали кататься?"
    assert body["place_share_body"].startswith(place["name"] + " — массовое катание")
    assert body["story_image_url"].endswith(f"/session/{sid}/story.png?i=1&d=2")
    assert missing.status_code == 404

    row = (
        await db_session.execute(
            text(
                "SELECT kind, share_context, arena_id, city_id, payload FROM client_share_events "
                "WHERE arena_id = :aid ORDER BY id DESC LIMIT 1"
            ),
            {"aid": place["arena_id"]},
        )
    ).one()
    assert row[0] == "place" and row[1] == "arena_card"
    assert row[3] == place["city_id"]
    assert row[4]["session_id"] == sid and row[4]["invite"] is True


@pytest.mark.asyncio
async def test_sitemap_lists_places_and_cities_for_search(app_use_test_db, db_session) -> None:
    place = await _place(db_session)
    hidden = await _place(db_session)
    await db_session.execute(
        text("UPDATE arena_profiles SET status = 'draft' WHERE arena_id = :id"), {"id": hidden["arena_id"]}
    )
    await db_session.commit()
    async with _client() as client:
        sm = await client.get("/sitemap.xml")
        robots = await client.get("/robots.txt")
    assert sm.status_code == 200 and sm.headers["content-type"].startswith("application/xml")
    assert place["path"] + "</loc>" in sm.text
    # TASK-266: /ice/{город}/today — переадресация на список, в индексе её нет.
    assert "/ice/" not in sm.text
    assert hidden["path"] + "</loc>" not in sm.text
    assert f"/c/{city_slug(place['city_name'])}</loc>" in sm.text
    assert "Sitemap: " in robots.text and "/sitemap.xml" in robots.text
    assert "Disallow: /api/" in robots.text


def test_city_day_page_links_every_rink_to_its_place_page() -> None:
    from src.application.ice_city_day_page import _arena_html

    html = _arena_html({"name": "Минск-Арена", "slug": "minsk-arena", "sessions": []}, city_name="Минск")
    assert '<a href="/p/minsk/minsk-arena">Минск-Арена</a>' in html
    # Без slug ссылки нет — мёртвой ссылки лучше не рисовать.
    assert "<a " not in _arena_html({"name": "Каток", "slug": None, "sessions": []}, city_name="Минск")


@pytest.mark.asyncio
async def test_share_preview_is_not_counted_and_channel_is(app_use_test_db, db_session) -> None:
    place = await _place(db_session)
    async with _client() as client:
        for _ in range(3):  # переключатели в шите
            await client.get(f"/api/public/arenas/{place['arena_id']}/share", params={"record": "false"})
        await client.get(f"/api/public/arenas/{place['arena_id']}/share", params={"channel": "telegram", "variant": "company"})
        # Чужой формат не пишется как есть (TASK-333).
        await client.get(f"/api/public/arenas/{place['arena_id']}/share", params={"channel": "copy", "variant": "<x>"})
    rows = (
        (
            await db_session.execute(
                text("SELECT payload FROM client_share_events WHERE arena_id = :aid"), {"aid": place["arena_id"]}
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 2
    by_channel = {r["channel"]: r for r in rows}
    assert by_channel["telegram"]["variant"] == "company"
    assert by_channel["copy"]["variant"] is None


@pytest.mark.asyncio
async def test_place_page_session_share_dock_and_nojs_messengers(app_use_test_db, db_session) -> None:
    """TASK-252: ?s= → «Позвать на …», no-JS мессенджеры, без раскрывашки «Позвать друзей»."""
    place = await _place(db_session, tickets_url="https://led.by/tickets")
    sid = await _add_future_session(db_session, place["arena_id"], days_ahead=1, starts_at_local="11:15")
    await db_session.commit()
    async with _client() as client:
        resp = await client.get(place["path"], params={"s": sid})
        css = await client.get("/static/share/place-share.css?v=1")
        js = await client.get("/static/share/place-share.js?v=1")
    html = resp.text
    assert resp.status_code == 200
    assert css.status_code == 200 and js.status_code == 200
    assert 'id="placeShareBtn"' in html and "Позвать на завтра 11:15" in html
    assert "place-share-zovi" not in html
    links_row = re.search(r'<div class="b-links">(.*?)</div>', html, re.S)
    assert links_row
    # Покупка — над полосой дней, не в нижнем ряду ссылок.
    assert "Купить билет онлайн" not in links_row.group(1)
    schedule = html.split('id="schedule"', 1)[1]
    # Карточка v2: касса — кнопкой в шапке блока, над полосой дней.
    assert schedule.index('class="b-buypill"') < schedule.index('class="b-sched')
    assert ">Открытка</a>" in links_row.group(1)
    # TASK-278: док виден и без JS — в нём «Открыть в Telegram»; «Позвать» ждёт скрипт
    # (без JS ей нечего открыть — ссылки мессенджеров под выбранным сеансом).
    assert 'id="placeShareDock" hidden' not in html
    assert 'id="placeShareBtn" hidden' in html
    dock = html.split('id="placeShareDock"', 1)[1].split("</div></div>", 1)[0]
    # «Приложение» живёт в панели «Позвать»; отдельной закреплённой кнопки у страницы нет.
    assert 'class="b-appbtn tg-out"' in dock and "open-telegram?startapp=arena_" in dock
    assert "via=app_button" in dock and ">Приложение<" in dock
    assert 'id="appButton"' not in html
    assert "place-share-dock__zovi" not in dock
    assert "place-share-fallback" in html and "viber://forward?text=" in html
    assert "Позвать друзей" not in html and "b-invite" not in html and 'class="b-share"' not in html
    assert f"{place['path']}?s={sid}" in html
    assert "mini-app-share-sheet.js" in html


def _share_button(html: str) -> str:
    match = re.search(r'id="placeShareBtn"[^>]*>([^<]+)', html)
    assert match, html
    return match.group(1)


@pytest.mark.asyncio
async def test_place_share_button_names_today_tomorrow_and_later(app_use_test_db, db_session) -> None:
    """TASK-252 rework: «Позвать на 22:15» / «на завтра 12:15» / «на сб 10:15»."""
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    from src.shared.public_display import invite_cta_when

    place = await _place(db_session)
    tz = ZoneInfo("Europe/Minsk")
    now = datetime.now(tz)
    today = now.date()
    later_at = datetime.combine(today + timedelta(days=3), datetime.min.time(), tzinfo=tz).replace(hour=10, minute=15)
    tomorrow_at = datetime.combine(today + timedelta(days=1), datetime.min.time(), tzinfo=tz).replace(hour=12, minute=15)
    from tests.api.test_public_arenas import _add_minsk_session

    sid_tomorrow = await _add_minsk_session(db_session, place["arena_id"], when=tomorrow_at)
    sid_later = await _add_minsk_session(db_session, place["arena_id"], when=later_at)
    sid_today = None
    today_at = (now + timedelta(hours=2)).replace(second=0, microsecond=0)
    if today_at.date() == today and today_at.minute != 15:
        today_at = today_at.replace(minute=15)
    if today_at.date() == today and today_at > now:
        sid_today = await _add_minsk_session(db_session, place["arena_id"], when=today_at)
    await db_session.commit()

    async with _client() as client:
        tomorrow = await client.get(place["path"], params={"s": sid_tomorrow})
        later = await client.get(place["path"], params={"s": sid_later})
        plain = await client.get(place["path"])
        today_page = await client.get(place["path"], params={"s": sid_today}) if sid_today else None

    assert _share_button(tomorrow.text) == "Позвать на " + invite_cta_when(tomorrow_at.date(), "12:15", today=today)
    assert _share_button(later.text) == "Позвать на " + invite_cta_when(later_at.date(), "10:15", today=today)
    if today_page is not None:
        clock = today_at.strftime("%H:%M")
        assert _share_button(today_page.text) == "Позвать на " + invite_cta_when(today, clock, today=today)
        assert "завтра" not in _share_button(today_page.text)
    else:
        assert _share_button(plain.text).startswith("Позвать на завтра ")


@pytest.mark.asyncio
async def test_share_sheet_assets_are_served_and_wired_into_the_arena_card(app_use_test_db) -> None:
    async with _client() as client:
        js = await client.get("/webapp/mini-app-share-sheet.js?v=1")
        css = await client.get("/webapp/mini-app-share-sheet.css?v=1")
        page = await client.get("/webapp/arena")
    assert js.status_code == 200 and "GlideShareSheet" in js.text
    assert css.status_code == 200 and css.headers["content-type"].startswith("text/css")
    assert "mini-app-share-sheet.js" in page.text and "mini-app-share-sheet.css" in page.text


@pytest.mark.asyncio
async def test_outdoor_rink_has_its_schedule_like_any_rink(app_use_test_db, db_session) -> None:
    """Уличный лёд — тоже массовое катание; раньше его расписание терялось."""
    place = await _place(db_session, venue_type="outdoor")
    await _add_future_session(db_session, place["arena_id"], days_ahead=2, starts_at_local="18:15")
    await db_session.commit()
    async with _client() as client:
        resp = await client.get(place["path"])
        card = await client.get(f"/api/public/arenas/{place['arena_id']}")
    assert "Массовое катание" in resp.text and "18:15" in resp.text
    assert "зависит от погоды" not in resp.text
    assert card.json()["has_skating"] is True


@pytest.mark.asyncio
async def test_slot_ten_days_ahead_is_not_called_past(app_use_test_db, db_session) -> None:
    """Шит предлагает сеансы на две недели; ссылка на них не должна говорить «прошёл»."""
    place = await _place(db_session)
    sid = await _add_future_session(db_session, place["arena_id"], days_ahead=10, starts_at_local="12:00")
    await db_session.commit()
    async with _client() as client:
        resp = await client.get(place["path"], params={"s": sid})
    assert "Сеанса из ссылки уже нет в расписании" not in resp.text
    assert 'id="plan"' in resp.text and "12:00" in resp.text


def test_hours_rows_label_complex_and_kassa() -> None:
    from src.application.place_page import _b_hours_rows

    chizh = _b_hours_rows(
        {
            "opening_hours": {
                "complex": {"open": "07:00", "close": "23:00"},
                "note": "комплекс: ежедневно 7:00–23:00. Кассы катания",
            }
        }
    )
    assert chizh == [("Комплекс", "7:00–23:00")]
    vitebsk = _b_hours_rows({"opening_hours": {"kassa": {"open": "11:00", "close": "21:00"}}})
    assert vitebsk == [("Касса", "11:00–21:00")]
    daily = _b_hours_rows({"opening_hours": {"daily": {"open": "07:00", "close": "23:00"}}})
    assert daily == [("Открыто", "каждый день 7:00–23:00")]


def test_hours_without_leading_zero_are_not_compared_as_strings() -> None:
    from datetime import datetime, timezone

    from src.application.place_page import open_now_label

    card = {"opening_hours": {"daily": {"open": "7:00", "close": "22:00"}}, "timezone": "Europe/Minsk"}
    noon_minsk = datetime(2026, 10, 2, 9, 0, tzinfo=timezone.utc)  # 12:00 по Минску
    assert open_now_label(card, now=noon_minsk) == "открыто до 22:00"
    broken = {"opening_hours": {"daily": {"open": "утром", "close": "22:00"}}}
    assert open_now_label(broken, now=noon_minsk) == ""


def test_place_without_published_media_shows_no_picture() -> None:
    """A11: нет published-медиа — страница без картинки. Файл в хранилище на просмотр не проверяем."""
    from datetime import datetime, timezone

    from src.application.place_page import render_place_page
    from src.application.style_b import media_url

    published = "/api/public/photos/arenas/38/card.jpg"
    assert media_url({"variants": {"card": published}}) == published
    assert media_url({"variants": {"hero": "javascript:alert(1)"}}) is None
    assert media_url(None) is None
    assert media_url({}) is None

    now = datetime(2026, 10, 13, 9, 0, tzinfo=timezone.utc)
    share = {"share_url": "https://x/p/x", "share_text": "x", "share_body": "x"}

    def page(hero: dict | None) -> str:
        return render_place_page(
            {
                "card": {
                    "name": "Бобруйск-арена",
                    "venue_type": "shop",
                    "city_name": "Бобруйск",
                    "country": "BY",
                    "hero": hero,
                },
                "today": now.date(),
                "now": now,
            },
            canonical_url="/p/x",
            base_path="/p/x",
            og_image_url="/p/x/og.png",
            story_image_url="/p/x/story.png",
            cta_url=None,
            city_page_url=None,
            share=share,
        )

    bare = page(None)
    assert '<img class="b-hero__img' not in bare
    assert "b-motif" in bare
    shown = page({"variants": {"card": published}})
    assert f'class="b-hero__img" src="{published}"' in shown


@pytest.mark.asyncio
def _assert_public_display_before_dependent_models(html: str, page: str) -> None:
    """TASK-250: public-display-model.js must load before models that call PublicDisplayModel."""
    pd = html.find("public-display-model.js")
    dependent = (
        "arena-card-model.js",
        "hub-ice-today-model.js",
        "ice-tab-model.js",
    )
    needs_pd = any(name in html for name in dependent)
    if not needs_pd:
        return
    assert pd >= 0, f"{page}: missing public-display-model.js"
    for name in dependent:
        pos = html.find(name)
        if pos >= 0:
            assert pd < pos, f"{page}: public-display-model.js must precede {name}"


@pytest.mark.asyncio
async def test_every_script_the_client_pages_load_is_actually_served(app_use_test_db) -> None:
    """catalog-geo-model.js годами отдавался с 404 — геолокация молча не работала.
    Ловим весь класс: каждый локальный <script>/<link> клиентских страниц должен отвечать 200."""
    pages = [
        "ice",
        "arena",
        "catalog?trainer_id=1",
        "client-home",
        "book?trainer_id=1",
        "client-bookings",
        "client-requests",
    ]
    async with _client() as client:
        for page in pages:
            html = (await client.get(f"/webapp/{page}")).text
            _assert_public_display_before_dependent_models(html, page)
            assets = re.findall(r'(?:src|href)="([a-z0-9-]+\.(?:js|css))\?v=[0-9]+"', html)
            assert assets, page
            for asset in set(assets):
                resp = await client.get(f"/webapp/{asset}?v=1")
                assert resp.status_code == 200, f"{page}: /webapp/{asset} → {resp.status_code}"


async def _add_ohm_session(db_session, arena_id: int, *, days_ahead: int, starts_at_local: str) -> int:
    from datetime import timedelta

    from src.application.ice_session_use_cases import create_ice_session
    from tests.api.test_public_arenas import _minsk_today

    created = await create_ice_session(
        db_session,
        arena_id,
        local_date=_minsk_today() + timedelta(days=days_ahead),
        starts_at_local=starts_at_local,
        duration_minutes=60,
        kind="hockey_practice",
        price_adult_minor=1700,
        price_child_minor=None,
        price_rental_minor=None,
    )
    return int(created["id"])


def _ohm_section(html: str) -> str:
    return html.split('id="ohm"', 1)[1].split("</section>", 1)[0]


@pytest.mark.asyncio
async def test_ohm_sessions_are_pickable_tickets_like_public_skate(app_use_test_db, db_session) -> None:
    """ОХМ — та же полоса дней и билеты, что у массового катания: сеанс можно выбрать и позвать."""
    place = await _place(db_session)
    await _add_future_session(db_session, place["arena_id"], days_ahead=1, starts_at_local="19:30")
    ohm_id = await _add_ohm_session(db_session, place["arena_id"], days_ahead=2, starts_at_local="08:30")
    await db_session.commit()

    async with _client() as client:
        resp = await client.get(place["path"])
        picked = await client.get(place["path"], params={"s": ohm_id})

    assert resp.status_code == 200
    ohm = _ohm_section(resp.text)
    assert 'class="b-sched"' in ohm and "b-table" not in ohm
    # Свой якорь у полосы ОХМ: дни массового катания (#d-…) не перехватывают её.
    assert 'href="#o-' in ohm and 'href="#d-' not in ohm
    assert f'data-session-id="{ohm_id}"' in ohm
    assert f'href="{place["path"]}?s={ohm_id}"' in ohm
    assert "b-ticket--dark" in ohm
    assert "8:30" in ohm

    # Ссылка на сеанс ОХМ открывает его день в полосе ОХМ и отмечает билет выбранным.
    ohm = _ohm_section(picked.text)
    assert re.search(r'class="b-day[^"]*b-day--current" id="o-', ohm)
    picked_ticket = (
        rf'class="b-ticket b-ticket--dark b-ticket--picked" href="[^"]*" rel="nofollow" data-session-id="{ohm_id}"'
    )
    assert re.search(picked_ticket, ohm)


@pytest.mark.asyncio
async def test_plan_card_is_a_hidden_template_without_session_link(app_use_test_db, db_session) -> None:
    """Без ``?s=`` блок «Выбранный сеанс» есть, но скрыт: его показывает тап по времени."""
    place = await _place(db_session)
    await _add_future_session(db_session, place["arena_id"], days_ahead=1, starts_at_local="19:30")
    await db_session.commit()

    async with _client() as client:
        resp = await client.get(place["path"])

    assert '<section class="b-sec" id="plan" hidden>' in resp.text
    assert '<span class="b-plan__time" hidden></span>' in resp.text
    assert "Выбранный сеанс" in resp.text


@pytest.mark.asyncio
async def test_plan_card_names_ohm_before_the_hall(app_use_test_db, db_session) -> None:
    """У ОХМ своё имя зала («Большая арена») не прячет тип: «ОХМ · Большая арена»."""
    place = await _place(db_session)
    ohm_id = await _add_ohm_session(db_session, place["arena_id"], days_ahead=1, starts_at_local="11:15")
    await db_session.execute(
        text("UPDATE ice_sessions SET session_label = 'Большая арена' WHERE id = :id"), {"id": ohm_id}
    )
    await db_session.commit()

    async with _client() as client:
        resp = await client.get(place["path"], params={"s": ohm_id})

    kind = re.search(r'<span class="b-plan__kind">([^<]+)</span>', resp.text)
    assert kind and kind.group(1).startswith("ОХМ · Большая арена"), kind and kind.group(1)
    assert 'class="b-plan__prices"' in resp.text
    assert "b-plan__line" not in resp.text


@pytest.mark.asyncio
async def test_schedule_price_is_the_week_floor_not_the_most_frequent(app_use_test_db, db_session) -> None:
    """Будни по 11, выходные по 12 (их больше): цена входа «от 11 BYN», а не «12 BYN» над билетами по 11."""
    place = await _place(db_session)
    for hhmm in ("12:00", "12:45"):
        await _add_future_session(db_session, place["arena_id"], days_ahead=1, starts_at_local=hhmm, price_adult_minor=1100)
    for hhmm in ("13:45", "14:45", "15:45"):
        await _add_future_session(db_session, place["arena_id"], days_ahead=2, starts_at_local=hhmm, price_adult_minor=1200)
    await db_session.commit()

    async with _client() as client:
        resp = await client.get(place["path"])

    schedule = resp.text.split('id="schedule"', 1)[1].split("</section>", 1)[0]
    assert '<b class="b-price__v">от 11 BYN</b>' in schedule
    # Билет пишет цену, только когда она выше минимума недели.
    assert "до 12:45 · 11 BYN" not in schedule and "до 12:45</span>" in schedule
    assert "· 12 BYN" in schedule


@pytest.mark.asyncio
async def test_indexnow_urls_match_sitemap_exactly(app_use_test_db, db_session, monkeypatch) -> None:
    """IndexNow берёт те же URL, что sitemap (в т.ч. прячет draft-места)."""
    from src.application.indexnow import arena_page_urls, fetch_sitemap_urls

    monkeypatch.setenv("WEBAPP_BASE_URL", "https://glide.example")
    monkeypatch.setenv("SITE_MATCHES_ENABLED", "true")
    monkeypatch.setenv("HOCKEY_MATCHES_ENABLED", "true")
    place = await _place(db_session)
    hidden = await _place(db_session)
    await db_session.execute(
        text("UPDATE arena_profiles SET status = 'draft' WHERE arena_id = :id"), {"id": hidden["arena_id"]}
    )
    await db_session.commit()
    async with _client() as client:
        sm = await client.get("/sitemap.xml")
    locs = re.findall(r"<loc>([^<]*)</loc>", sm.text)
    assert "https://glide.example/kk" in locs
    assert "https://glide.example/hockey/dinamo-minsk" in locs
    assert await fetch_sitemap_urls(db_session) == locs
    assert await arena_page_urls(db_session, hidden["arena_id"]) == []
    urls = await arena_page_urls(db_session, place["arena_id"])
    assert len(urls) == 2 and all(u in locs for u in urls)


@pytest.mark.asyncio
async def test_ice_without_public_skating_says_so_and_sends_to_a_rink_nearby(app_use_test_db, db_session) -> None:
    """Олимпик-арена: лёд по записи. Страница не обещает расписание, колокольчика нет, рядом — каток с сеансом."""
    place = await _place(db_session, name=f"Олимпик {uuid.uuid4().hex[:6]}", amenities={"hockey_center": True})
    neighbour_name = f"Соседний каток {uuid.uuid4().hex[:6]}"
    neighbour = await _insert_arena(db_session, place["city_id"], name=neighbour_name)
    await _add_future_session(db_session, neighbour, days_ahead=1, starts_at_local="19:30")
    await db_session.commit()

    async with _client() as client:
        resp = await client.get(place["path"])
    assert resp.status_code == 200, resp.text
    html = resp.text
    title = re.search(r"<title>(.*?)</title>", html, re.S).group(1)
    assert "каток без массового катания" in title
    assert "Массовое катание —" not in title
    assert _meta(html, "description").startswith("Массового катания здесь нет")
    assert "Массового катания здесь нет: лёд — для команд" in html
    assert neighbour_name in html and "19:30" in html
    assert "на сайте катка" not in html
    assert "watch_" not in html, "колокольчик расписания здесь ничего не ждёт"


def _watch_url(base_url, *, start_param, **_kwargs):
    return f"https://t.me/glide_test_bot?start={start_param}"


@pytest.mark.asyncio
async def test_partial_week_offers_schedule_watch_under_the_days(app_use_test_db, db_session, monkeypatch) -> None:
    """Сегодня есть сеансы, дальше прочерки: под днями кнопка в Telegram, не вместо «Позвать»."""
    monkeypatch.setattr("src.application.place_links.public_telegram_cta_url", _watch_url)
    place = await _place(db_session)
    await _add_future_session(db_session, place["arena_id"], days_ahead=1, starts_at_local="16:15")
    await db_session.commit()
    async with _client() as client:
        resp = await client.get(place["path"])
    assert resp.status_code == 200, resp.text
    schedule = resp.text.split('id="schedule"', 1)[1].split("</section>", 1)[0]
    assert 'class="b-watch"' in schedule
    assert "сообщать о новом расписании" in schedule
    assert "b-watch__arrow" in schedule and "b-watch__tg" in schedule
    assert f"start=watch_{place['arena_id']}" in schedule
    plan = resp.text.split('id="plan"', 1)[1].split("</section>", 1)[0]
    assert "Я иду" in plan and "b-plan__go" in plan
    assert "Отметка через бота Glide в Telegram" in plan
    assert "Ждём Telegram" in plan and "Позвать своих" in plan and "Передумал" in plan
    assert "going-tickets/open" in plan and "action=go" in plan and "action=ungo" in plan
    assert plan.count('rel="nofollow"') >= 3
    hrefs = re.findall(r'href="([^"]*going-tickets/open[^"]*)"', plan)
    assert hrefs and all("k=" not in href for href in hrefs)
    assert schedule.index('class="b-sched"') < schedule.index('class="b-tickets"') < schedule.index('class="b-watch"')
    assert "Позвать" in resp.text


@pytest.mark.asyncio
async def test_empty_schedule_keeps_the_wait_block_without_the_day_button(app_use_test_db, db_session, monkeypatch) -> None:
    """Сеансов нет: остаётся прежний блок ожидания, полоса под днями не рисуется."""
    monkeypatch.setattr("src.application.place_links.public_telegram_cta_url", _watch_url)
    place = await _place(db_session)
    await db_session.commit()
    async with _client() as client:
        resp = await client.get(place["path"])
    assert resp.status_code == 200, resp.text
    assert 'class="b-watch"' not in resp.text


@pytest.mark.asyncio
async def test_place_page_shows_nearby_cities_block_at_the_bottom(app_use_test_db, db_session) -> None:
    """Один каток в городе → «Лёд рядом» = соседние города с сеансом (как на /c/)."""
    here = await _place(db_session, name=f"Каток здесь {uuid.uuid4().hex[:6]}")
    # Координаты в стороне от минских фикстур — иначе LIMIT 3 в nearby съедают чужие города.
    await db_session.execute(
        text("UPDATE arenas SET latitude = 51.10, longitude = 24.10 WHERE id = :id"),
        {"id": here["arena_id"]},
    )
    near_city = f"Рядомск {uuid.uuid4().hex[:6]}"
    near_city_id = await _insert_city(db_session, name=near_city)
    near_arena = await _insert_arena(
        db_session,
        near_city_id,
        name=f"Каток рядом {uuid.uuid4().hex[:6]}",
        latitude=51.20,
        longitude=24.20,
    )
    # Завтра: окно «Льда рядом» — от начала сегодняшнего дня на двое суток, так что тест не зависит от часа запуска.
    await _add_future_session(db_session, near_arena, days_ahead=1, starts_at_local="12:45")
    far_city = f"Далёск {uuid.uuid4().hex[:6]}"
    far_city_id = await _insert_city(db_session, name=far_city)
    far_arena = await _insert_arena(
        db_session,
        far_city_id,
        name=f"Каток далеко {uuid.uuid4().hex[:6]}",
        latitude=55.20,
        longitude=30.20,
    )
    await _add_future_session(db_session, far_arena, days_ahead=1, starts_at_local="13:00")
    await db_session.commit()

    async with _client() as client:
        resp = await client.get(here["path"])
    assert resp.status_code == 200, resp.text
    html = resp.text
    assert "Лёд рядом" in html
    assert near_city in html
    assert f'/p/{city_slug(near_city)}/' in html
    assert "Все города" in html
    assert 'href="/#cities"' in html
    # Блок в самом низу тела: после контактов / about.
    assert html.rfind("Лёд рядом") > html.rfind('class="b-sec')
    near_slug = (
        await db_session.execute(
            text("SELECT slug FROM arena_profiles WHERE arena_id = :id"), {"id": near_arena}
        )
    ).scalar_one()
    assert f'/p/{city_slug(near_city)}/{near_slug}' in html


@pytest.mark.asyncio
async def test_place_page_nearby_prefers_other_rinks_in_same_city(app_use_test_db, db_session) -> None:
    """В городе несколько катков → «Лёд рядом» показывает их, а не соседние города."""
    here = await _place(db_session, name=f"Минск-Арена {uuid.uuid4().hex[:6]}")
    await db_session.execute(
        text("UPDATE arenas SET latitude = 53.938, longitude = 27.566 WHERE id = :id"),
        {"id": here["arena_id"]},
    )
    peer_name = f"Чижовка {uuid.uuid4().hex[:6]}"
    peer_id = await _insert_arena(
        db_session,
        here["city_id"],
        name=peer_name,
        latitude=53.870,
        longitude=27.630,
    )
    peer_slug = (
        await db_session.execute(text("SELECT slug FROM arena_profiles WHERE arena_id = :id"), {"id": peer_id})
    ).scalar_one()
    await _add_future_session(db_session, peer_id, days_ahead=1, starts_at_local="12:15")

    other_city = f"Раубичи {uuid.uuid4().hex[:6]}"
    other_city_id = await _insert_city(db_session, name=other_city)
    other_arena = await _insert_arena(
        db_session,
        other_city_id,
        name=f"Раубичи-арена {uuid.uuid4().hex[:6]}",
        latitude=54.05,
        longitude=27.70,
    )
    await _add_future_session(db_session, other_arena, days_ahead=1, starts_at_local="12:30")
    await db_session.commit()

    async with _client() as client:
        resp = await client.get(here["path"])
    assert resp.status_code == 200, resp.text
    html = resp.text
    assert "Лёд рядом" in html
    assert peer_name in html
    assert f'/p/{city_slug(here["city_name"])}/{peer_slug}' in html
    assert other_city not in html
    assert f'/c/{city_slug(other_city)}' not in html


@pytest.mark.asyncio
async def test_minsk_rink_answer_line_and_manual_stamp_from_db(app_use_test_db, db_session) -> None:
    """TASK-424: каток Минска из БД — строка-ответ вне nosnippet, ручное свежее расписание со штампом."""
    from datetime import datetime, timezone

    from src.application.place_page import load_place_view, render_place_page

    city_id = await _insert_city(db_session, name="Минск")
    arena_id = await _insert_arena(db_session, city_id, name=f"Каток {uuid.uuid4().hex[:6]}", phone="+375 29 111-22-33")
    now = datetime.now(timezone.utc)
    for day in range(1, 7):
        await _add_future_session(db_session, arena_id, days_ahead=day, starts_at_local="19:00", observed_at=now)
    await db_session.commit()

    view = await load_place_view(db_session, str(arena_id))
    html = render_place_page(
        view,
        canonical_url="https://glideclub.by/p/minsk/x",
        base_path="/p/minsk/x",
        og_image_url="https://glideclub.by/og.png",
        story_image_url="https://glideclub.by/s.png",
        cta_url=None,
        city_page_url="https://glideclub.by/c/minsk",
        share={"share_url": "https://glideclub.by/p/minsk/x", "text": "", "title": ""},
    )
    sched = html.split('id="schedule"', 1)[1].split("</section>", 1)[0]
    assert not sched.startswith(" data-nosnippet")
    line = re.search(r'<p class="b-brief">([^<]+)</p>', sched)
    assert line and "19:00" in line.group(1)
    assert not re.search(r"сегодня|завтра|\d{1,2}\.\d{2}", line.group(1))
    # Ручное расписание (без парсера), правка только что — штамп без ссылки на сайт.
    assert re.search(r'<div class="b-proof" data-nosnippet>.*?Проверено \d{2}\.\d{2}</span></div>', sched)
    assert "<div data-glide-session-list-root data-nosnippet>" in sched
    assert "Расписание может меняться" not in html


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("fetch_mode", "url", "linked"),
    [("server", "https://rink.example.by/schedule", True), ("manual", "https://www.instagram.com/rink/", False)],
)
async def test_minsk_stamp_links_site_source_not_instagram(
    app_use_test_db, db_session, fetch_mode: str, url: str, linked: bool
) -> None:
    """TASK-424: источник «сайт катка» в arena_schedule_sources → ссылка; ручное из Instagram → без ссылки."""
    from datetime import datetime, timezone

    from src.application.admin_ice_sources import detect_source_kind
    from src.application.place_page import _b_proof, load_place_view

    city_id = await _insert_city(db_session, name="Минск")
    arena_id = await _insert_arena(db_session, city_id, name=f"Каток {uuid.uuid4().hex[:6]}", phone="+375 29 111-22-33")
    await db_session.execute(
        text(
            "INSERT INTO arena_schedule_sources (arena_id, source_url, source_kind, fetch_mode) "
            "VALUES (:a, :u, :k, :m)"
        ),
        {"a": arena_id, "u": url, "k": detect_source_kind(url), "m": fetch_mode},
    )
    await _add_future_session(
        db_session, arena_id, days_ahead=1, starts_at_local="19:00", observed_at=datetime.now(timezone.utc)
    )
    await db_session.commit()

    view = await load_place_view(db_session, str(arena_id))
    assert view["card"]["freshness"]["schedule_auto"] is False  # задания парсера нет, как в превью
    proof = _b_proof(view)
    assert "Проверено " in proof
    assert (f'href="{url}"' in proof) is linked
    assert ("на&nbsp;<a" in proof) is linked
