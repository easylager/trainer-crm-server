import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.methods import SendPhoto
from aiogram.types import FSInputFile
from PIL import Image
from sqlalchemy import text

from scripts.render_giveaway_idea import render
from src.application.catalog_consumer_events import telegram_actor_hash
from src.application.release_comms_use_cases import (
    KK_PROMO_OPTOUT_CALLBACK,
    SEGMENT_DORMANT,
    SEGMENT_GIVEAWAY_PARTICIPANTS,
    broadcast_release_comms,
    fetch_audience_telegram_ids,
    parse_release_comms_file,
    record_kk_promo_optout,
)
from src.shared.config import Settings
from tests.application.test_ice_forecast import _arena, _booking_at, _city, _client, _session_city
from tests.conftest import unique_test_telegram_id
from tests.application.test_release_comms_by_clients import _ru_city

CAMPAIGNS = Path(__file__).resolve().parents[2] / "docs/release-comms"


def _campaign(slug):
    return parse_release_comms_file(CAMPAIGNS / f"2027-01-giveaway-{slug}.clients.md")


def test_render_card(tmp_path):
    path = tmp_path / "card.jpg"
    render(path)
    with Image.open(path) as card:
        assert card.format == "JPEG"
        assert card.size == (1280, 720)
        card.load()
        assert card.getextrema()[0][0] < card.getextrema()[0][1]


def test_caption_limit(tmp_path):
    path = tmp_path / "message.md"
    header = f"---\nphoto: {_campaign('idea').photo}\n---\n"
    path.write_text(header + "я" * 1024)
    assert len(parse_release_comms_file(path).html_body) == 1024
    path.write_text(header + "я" * 1025)
    with pytest.raises(ValueError, match="1024"):
        parse_release_comms_file(path)
    path.write_text("я" * 1025)
    assert parse_release_comms_file(path).photo is None


async def _recipient(db, city, *, entry=False, sandbox=False, banned=False):
    client, tid = await _client(db, sandbox=sandbox)
    await _session_city(db, tid, city)
    for table in ("clients", "client_sessions"):
        await db.execute(
            text(f"UPDATE {table} SET updated_at = now() - interval '15 days' WHERE telegram_id = :tid"),
            {"tid": tid},
        )
    if entry:
        await db.execute(
            text("""
                INSERT INTO glide_giveaway_entries (client_id, telegram_id, instagram_nick, disqualified_at)
                VALUES (:client, :tid, :nick, CASE WHEN :banned THEN now() END)
            """),
            {"client": client, "tid": tid, "nick": str(tid), "banned": banned},
        )
    return tid


@pytest.mark.asyncio
@pytest.mark.parametrize("segment", [SEGMENT_GIVEAWAY_PARTICIPANTS, SEGMENT_DORMANT])
async def test_giveaway_exclusions(db_session, monkeypatch, segment):
    monkeypatch.setenv("CATALOG_ACTOR_HMAC_SECRET", "a" * 32)
    by = await _city(db_session, "Минск")
    entry = segment == SEGMENT_GIVEAWAY_PARTICIPANTS
    eligible = await _recipient(db_session, by, entry=entry)
    excluded = {
        await _recipient(db_session, by, entry=not entry),
        await _recipient(db_session, by, entry=True, banned=True),
        await _recipient(db_session, by, entry=entry, sandbox=True),
    }
    abroad = {
        await _recipient(db_session, await _ru_city(db_session), entry=entry),
        await _recipient(db_session, None, entry=entry),
    }
    # Участникам конкурса страна не важна, а неактивным не-участникам по-прежнему нужна Беларусь.
    if entry:
        included_abroad = abroad
    else:
        included_abroad = set()
        excluded |= abroad
    opted_out = await _recipient(db_session, by, entry=entry)
    await record_kk_promo_optout(db_session, opted_out)
    excluded.add(opted_out)
    for table, column, key in [
        ("warm_prefs", "opted_out_at", "telegram_id"),
        ("warm_prefs", "bot_blocked_at", "telegram_id"),
        ("hockey_player_prefs", "bot_blocked_at", "player_key"),
    ]:
        tid = await _recipient(db_session, by, entry=entry)
        await db_session.execute(text(f"INSERT INTO {table} ({key}, {column}) VALUES (:tid, now())"), {"tid": tid})
        excluded.add(tid)
    unreachable = await _recipient(db_session, by, entry=entry)
    await db_session.execute(
        text("""
            INSERT INTO client_broadcast_log (telegram_id, campaign_key, status, error)
            VALUES (:tid, 'old', 'failed', 'chat not found')
        """),
        {"tid": unreachable},
    )
    excluded.add(unreachable)
    ids = await fetch_audience_telegram_ids(db_session, "clients", segment=segment)
    assert eligible in ids
    assert included_abroad <= set(ids)
    assert excluded.isdisjoint(ids)


@pytest.mark.asyncio
async def test_dormant_uses_latest_visit_and_strict_cutoff(db_session, monkeypatch):
    monkeypatch.setenv("CATALOG_ACTOR_HMAC_SECRET", "b" * 32)
    by = await _city(db_session, "Минск")
    old = await _recipient(db_session, by)
    recent = await _recipient(db_session, by)
    boundary = await _recipient(db_session, by)
    fresh_client = await _recipient(db_session, by)
    fresh_session = await _recipient(db_session, by)
    for table, tid in [("clients", fresh_client), ("client_sessions", fresh_session)]:
        await db_session.execute(
            text(f"UPDATE {table} SET updated_at = now() - interval '14 days' WHERE telegram_id = :tid"),
            {"tid": tid},
        )
    for tid, days, kind in [
        (old, 15, "miniapp_catalog_entry"),
        (old, 1, "public_page_view"),
        (recent, 20, "miniapp_catalog_entry"),
        (recent, 1, "miniapp_catalog_entry"),
        (boundary, 14, "miniapp_catalog_entry"),
    ]:
        await db_session.execute(
            text("""
                INSERT INTO catalog_consumer_events (actor_hash, kind, surface, occurred_at)
                VALUES (:actor, :kind, 'catalog', now() - :days * interval '1 day')
            """),
            {"actor": telegram_actor_hash(tid), "kind": kind, "days": days},
        )
    ids = await fetch_audience_telegram_ids(db_session, "clients", segment=SEGMENT_DORMANT)
    assert old in ids
    assert {recent, boundary, fresh_client, fresh_session}.isdisjoint(ids)


@pytest.mark.asyncio
async def test_dormant_needs_hmac(db_session, monkeypatch):
    await _recipient(db_session, await _city(db_session, "Минск"))
    monkeypatch.setattr("src.application.catalog_consumer_events.telegram_actor_hash", lambda tid: None)
    with pytest.raises(ValueError, match="CATALOG_ACTOR_HMAC_SECRET"):
        await fetch_audience_telegram_ids(db_session, "clients", segment=SEGMENT_DORMANT)


@pytest.mark.asyncio
@pytest.mark.parametrize("slug,segment", [("idea", SEGMENT_GIVEAWAY_PARTICIPANTS), ("return", SEGMENT_DORMANT)])
async def test_photo_draft_preview_and_dry_run(db_session, slug, segment):
    spec = _campaign(slug)
    assert spec.draft and spec.require_reachable and spec.segment == segment
    bot = SimpleNamespace(send_photo=AsyncMock(return_value=SimpleNamespace(photo=[])))
    settings = Settings(webapp_base_url="https://glide.test")
    with pytest.raises(ValueError, match="draft"):
        await broadcast_release_comms(db_session, spec, settings=settings, bot=bot)
    dry = await broadcast_release_comms(db_session, spec, settings=settings, bot=bot, dry_run=True, chat_id=7)
    assert dry.would_send == 1 and not bot.send_photo.called
    result = await broadcast_release_comms(db_session, spec, settings=settings, bot=bot, chat_id=7, send_delay_sec=0)
    assert result.sent == 1
    args = bot.send_photo.call_args.kwargs
    assert args["chat_id"] == 7 and args["caption"] == spec.html_body
    assert isinstance(args["photo"], FSInputFile)
    rows = args["reply_markup"].inline_keyboard
    assert rows[0][0].web_app.url == "https://glide.test/webapp/giveaway"
    if segment == SEGMENT_GIVEAWAY_PARTICIPANTS:
        assert len(rows) == 1 and rows[0][0].text == "Предложить идею"
        assert all(b.callback_data != KK_PROMO_OPTOUT_CALLBACK for row in rows for b in row)
    else:
        assert len(rows) == 2 and rows[0][0].text == "Открыть конкурс"
        assert rows[1][0].callback_data == KK_PROMO_OPTOUT_CALLBACK
    assert not await db_session.scalar(text("SELECT count(*) FROM client_broadcast_log"))


@pytest.mark.asyncio
async def test_photo_wave_cache_fallback_retry_and_journal(db_session, monkeypatch):
    by = await _city(db_session, "Минск")
    ids = {await _recipient(db_session, by, entry=True) for _ in range(4)}
    spec = replace(_campaign("idea"), draft=False)
    method = SendPhoto(chat_id=1, photo="x")
    upload = SimpleNamespace(photo=[SimpleNamespace(file_id="small"), SimpleNamespace(file_id="big")])
    refreshed = SimpleNamespace(photo=[SimpleNamespace(file_id="new")])
    bot = SimpleNamespace(
        id=123,
        send_photo=AsyncMock(side_effect=[
            upload, TelegramRetryAfter(method=method, message="retry", retry_after=2), upload,
            TelegramBadRequest(method=method, message="wrong file identifier"), refreshed, refreshed,
        ]),
    )
    sleep = AsyncMock()
    monkeypatch.setattr("src.application.release_comms_use_cases.asyncio.sleep", sleep)
    options = dict(settings=Settings(webapp_base_url="https://glide.test"), bot=bot)
    dry = await broadcast_release_comms(db_session, spec, dry_run=True, percent=50, **options)
    assert dry.would_send == 2 and not bot.send_photo.called
    for percent, limit, expected in [(50, 1, 1), (50, 3, 1), (100, 4, 2), (100, 4, 0)]:
        result = await broadcast_release_comms(db_session, spec, percent=percent, limit=limit, **options)
        assert result.sent == expected and result.failed == 0
    calls = [call.kwargs for call in bot.send_photo.call_args_list]
    assert [c["photo"] if isinstance(c["photo"], str) else "upload" for c in calls] == [
        "upload", "big", "big", "big", "upload", "new"
    ]
    assert calls[1]["chat_id"] == calls[2]["chat_id"]
    assert calls[3]["chat_id"] == calls[4]["chat_id"]
    assert {c["chat_id"] for c in calls} == ids
    assert [call.args[0] for call in sleep.call_args_list] == [0.05, 2.5, 0.05, 0.05, 0.05]
    logged = await db_session.scalars(
        text("SELECT telegram_id FROM client_broadcast_log WHERE campaign_key = :key AND status = 'sent'"),
        {"key": spec.release_id},
    )
    assert set(logged) == ids
    with pytest.raises(ValueError, match="force"):
        await broadcast_release_comms(db_session, spec, force=True, **options)


@pytest.mark.asyncio
async def test_interrupted_photo_send_is_not_repeated(db_session, monkeypatch):
    monkeypatch.setenv("CATALOG_ACTOR_HMAC_SECRET", "c" * 32)
    tid = await _recipient(db_session, await _city(db_session, "Минск"))
    spec = replace(_campaign("return"), draft=False)
    bot = SimpleNamespace(id=456, send_photo=AsyncMock(side_effect=asyncio.CancelledError))
    options = dict(settings=Settings(webapp_base_url="https://glide.test"), bot=bot)
    with pytest.raises(asyncio.CancelledError):
        await broadcast_release_comms(db_session, spec, **options)
    assert bot.send_photo.call_args.kwargs["chat_id"] == tid
    result = await broadcast_release_comms(db_session, spec, **options)
    assert result.skipped == 1 and result.sent == 0
    assert bot.send_photo.await_count == 1


@pytest.mark.asyncio
async def test_bad_caption_does_not_trigger_upload(db_session):
    spec = _campaign("idea")
    method = SendPhoto(chat_id=1, photo="x")
    bot = SimpleNamespace(
        id=789,
        send_photo=AsyncMock(side_effect=[
            SimpleNamespace(photo=[SimpleNamespace(file_id="cached")]),
            TelegramBadRequest(method=method, message="can't parse entities"),
        ]),
    )
    options = dict(settings=Settings(webapp_base_url="https://glide.test"), bot=bot, send_delay_sec=0)
    assert (await broadcast_release_comms(db_session, spec, chat_id=1, **options)).sent == 1
    assert (await broadcast_release_comms(db_session, spec, chat_id=2, **options)).failed == 1
    assert bot.send_photo.await_count == 2
    assert bot.send_photo.call_args.kwargs["photo"] == "cached"


@pytest.mark.asyncio
async def test_family_member_without_own_client_gets_participants(db_session, monkeypatch):
    monkeypatch.setenv("CATALOG_ACTOR_HMAC_SECRET", "d" * 32)
    by = await _city(db_session, "Минск")
    owner_id, _owner_tid = await _client(db_session)
    member_tid = unique_test_telegram_id()
    await db_session.execute(
        text(
            "INSERT INTO client_family_access_members (primary_client_id, member_telegram_id) "
            "VALUES (:cid, :tid)"
        ),
        {"cid": owner_id, "tid": member_tid},
    )
    await _session_city(db_session, member_tid, by)
    await db_session.execute(
        text("""
            INSERT INTO glide_giveaway_entries (client_id, telegram_id, instagram_nick)
            VALUES (:cid, :tid, :nick)
        """),
        {"cid": owner_id, "tid": member_tid, "nick": f"fam{member_tid}"},
    )
    assert not await db_session.scalar(
        text("SELECT count(*) FROM clients WHERE telegram_id = :tid"), {"tid": member_tid}
    )
    ids = await fetch_audience_telegram_ids(db_session, "clients", segment=SEGMENT_GIVEAWAY_PARTICIPANTS)
    assert member_tid in ids
    dormant = await fetch_audience_telegram_ids(db_session, "clients", segment=SEGMENT_DORMANT)
    assert member_tid not in dormant


@pytest.mark.asyncio
async def test_session_only_dormant_user_is_included(db_session, monkeypatch):
    monkeypatch.setenv("CATALOG_ACTOR_HMAC_SECRET", "e" * 32)
    by = await _city(db_session, "Минск")
    old_tid = unique_test_telegram_id()
    fresh_tid = unique_test_telegram_id()
    for tid in (old_tid, fresh_tid):
        await _session_city(db_session, tid, by)
        assert not await db_session.scalar(
            text("SELECT count(*) FROM clients WHERE telegram_id = :tid"), {"tid": tid}
        )
    await db_session.execute(
        text("UPDATE client_sessions SET updated_at = now() - interval '15 days' WHERE telegram_id = :tid"),
        {"tid": old_tid},
    )
    ids = await fetch_audience_telegram_ids(db_session, "clients", segment=SEGMENT_DORMANT)
    assert old_tid in ids
    assert fresh_tid not in ids


@pytest.mark.asyncio
async def test_family_country_follows_latest_booking_without_session_city(db_session):
    owner_id, _ = await _client(db_session)
    member = unique_test_telegram_id()
    await db_session.execute(
        text("INSERT INTO client_family_access_members (primary_client_id, member_telegram_id) VALUES (:cid, :tid)"),
        {"cid": owner_id, "tid": member},
    )
    await db_session.execute(
        text("INSERT INTO glide_giveaway_entries (client_id, telegram_id, instagram_nick) VALUES (:cid, :tid, :nick)"),
        {"cid": owner_id, "tid": member, "nick": str(member)},
    )
    by = await _arena(db_session, await _city(db_session, "Минск"), "Минск", "gw-by", None)
    ru = await _arena(db_session, await _ru_city(db_session), "Россия", "gw-ru", None)
    await _booking_at(db_session, owner_id, by)
    assert member in await fetch_audience_telegram_ids(db_session, "clients", segment=SEGMENT_GIVEAWAY_PARTICIPANTS)
    await _booking_at(db_session, owner_id, ru)
    assert member in await fetch_audience_telegram_ids(db_session, "clients", segment=SEGMENT_GIVEAWAY_PARTICIPANTS)


@pytest.mark.asyncio
async def test_idea_campaign_excludes_only_active_ideas(db_session):
    tid = await _recipient(db_session, await _city(db_session, "Минск"), entry=True)
    await db_session.execute(
        text("""
            INSERT INTO glide_giveaway_ideas (entry_id, body, submitted_at)
            SELECT id, 'Показать цены на лёд', now() FROM glide_giveaway_entries WHERE telegram_id = :tid
        """),
        {"tid": tid},
    )
    assert tid not in await fetch_audience_telegram_ids(db_session, "clients", segment=SEGMENT_GIVEAWAY_PARTICIPANTS)
    await db_session.execute(
        text("""
            UPDATE glide_giveaway_ideas SET rejected_at = now(), rejected_by = 42
            WHERE entry_id = (SELECT id FROM glide_giveaway_entries WHERE telegram_id = :tid)
        """),
        {"tid": tid},
    )
    assert tid in await fetch_audience_telegram_ids(db_session, "clients", segment=SEGMENT_GIVEAWAY_PARTICIPANTS)


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ["forbidden", "chat not found"])
async def test_latest_refusal_overrides_old_delivery_until_new_write_access(db_session, monkeypatch, error):
    monkeypatch.setenv("CATALOG_ACTOR_HMAC_SECRET", "h" * 32)
    tid = await _recipient(db_session, await _city(db_session, "Минск"), entry=True)
    await db_session.execute(
        text("""
            INSERT INTO client_broadcast_log (telegram_id, campaign_key, status, error, sent_at)
            VALUES (:tid, 'success', 'sent', NULL, now() - interval '2 days'),
                   (:tid, 'refusal', 'failed', :error, now() - interval '1 day')
        """),
        {"tid": tid, "error": error},
    )
    assert tid not in await fetch_audience_telegram_ids(db_session, "clients", segment=SEGMENT_GIVEAWAY_PARTICIPANTS)
    await db_session.execute(
        text("""
            INSERT INTO platform_audit_events (event_type, actor_type, actor_id, source)
            VALUES ('write_access_granted', 'client', :actor, 'test')
        """),
        {"actor": telegram_actor_hash(tid)},
    )
    assert tid in await fetch_audience_telegram_ids(db_session, "clients", segment=SEGMENT_GIVEAWAY_PARTICIPANTS)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["optout", "ban", "join", "retry"])
async def test_rechecks_giveaway_before_delivery(db_session, monkeypatch, change):
    monkeypatch.setenv("CATALOG_ACTOR_HMAC_SECRET", "r" * 32)
    by = await _city(db_session, "Минск")
    participants = change != "join"
    for _ in range(2):
        await _recipient(db_session, by, entry=participants)
    spec = replace(_campaign("idea" if participants else "return"), draft=False)
    settings = Settings(webapp_base_url="https://glide.test")
    dry = await broadcast_release_comms(db_session, spec, settings=settings, dry_run=True)
    first, second = dry.sample_ids
    target = first if change == "retry" else second

    async def change_audience(**kwargs):
        if kwargs["chat_id"] != first:
            return
        if change == "ban":
            await db_session.execute(
                text("UPDATE glide_giveaway_entries SET disqualified_at = now() WHERE telegram_id = :tid"),
                {"tid": target},
            )
        elif change == "join":
            await db_session.execute(
                text("""
                    INSERT INTO glide_giveaway_entries (client_id, telegram_id, instagram_nick)
                    SELECT id, telegram_id, :nick FROM clients WHERE telegram_id = :tid
                """),
                {"tid": target, "nick": str(target)},
            )
        else:
            await record_kk_promo_optout(db_session, target)
        if change == "retry":
            raise TelegramRetryAfter(method=SendPhoto(chat_id=first, photo="x"), message="retry", retry_after=1)

    bot = SimpleNamespace(id=987, send_photo=AsyncMock(side_effect=change_audience))
    monkeypatch.setattr("src.application.release_comms_use_cases.asyncio.sleep", AsyncMock())
    result = await broadcast_release_comms(db_session, spec, settings=settings, bot=bot, send_delay_sec=0)
    assert (result.sent, result.skipped, result.failed) == (1, 1, 0)
    assert bot.send_photo.await_count == (2 if change == "retry" else 1)
    assert not await db_session.scalar(
        text("SELECT count(*) FROM client_broadcast_log WHERE telegram_id = :tid AND campaign_key = :key"),
        {"tid": target, "key": spec.release_id},
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("city", ["none", "ru"])
async def test_participant_without_belarus_city_is_included_and_rechecked(db_session, monkeypatch, city):
    monkeypatch.setenv("CATALOG_ACTOR_HMAC_SECRET", "n" * 32)
    by = await _city(db_session, "Минск")
    abroad_city = None if city == "none" else await _ru_city(db_session)
    await _recipient(db_session, by, entry=True)
    target = await _recipient(db_session, abroad_city, entry=True)
    assert not await db_session.scalar(
        text(
            "SELECT count(*) FROM bookings b JOIN clients c ON c.id = b.client_id WHERE c.telegram_id = :tid"
        ),
        {"tid": target},
    )
    ids = await fetch_audience_telegram_ids(db_session, "clients", segment=SEGMENT_GIVEAWAY_PARTICIPANTS)
    assert target in ids

    # Перепроверка перед отправкой использует тот же отбор и тоже не требует Беларусь.
    spec = replace(_campaign("idea"), draft=False)
    settings = Settings(webapp_base_url="https://glide.test")
    bot = SimpleNamespace(id=987, send_photo=AsyncMock())
    result = await broadcast_release_comms(db_session, spec, settings=settings, bot=bot, send_delay_sec=0)
    sent_to = {call.kwargs["chat_id"] for call in bot.send_photo.await_args_list}
    assert target in sent_to
    assert result.failed == 0


@pytest.mark.asyncio
async def test_participant_outside_client_pool_is_included(db_session, monkeypatch):
    monkeypatch.setenv("CATALOG_ACTOR_HMAC_SECRET", "p" * 32)
    owner_id, _ = await _client(db_session)
    tid = unique_test_telegram_id()
    await db_session.execute(
        text("INSERT INTO glide_giveaway_entries (client_id, telegram_id, instagram_nick) VALUES (:cid, :tid, :nick)"),
        {"cid": owner_id, "tid": tid, "nick": f"pool{tid}"},
    )
    for table, column in [
        ("clients", "telegram_id"),
        ("client_sessions", "telegram_id"),
        ("client_family_access_members", "member_telegram_id"),
    ]:
        assert not await db_session.scalar(
            text(f"SELECT count(*) FROM {table} WHERE {column} = :tid"), {"tid": tid}
        )
    ids = await fetch_audience_telegram_ids(db_session, "clients", segment=SEGMENT_GIVEAWAY_PARTICIPANTS)
    assert tid in ids

    await db_session.execute(
        text("UPDATE glide_giveaway_entries SET disqualified_at = now() WHERE telegram_id = :tid"), {"tid": tid}
    )
    ids = await fetch_audience_telegram_ids(db_session, "clients", segment=SEGMENT_GIVEAWAY_PARTICIPANTS)
    assert tid not in ids


@pytest.mark.asyncio
async def test_dormant_still_requires_belarus(db_session, monkeypatch):
    monkeypatch.setenv("CATALOG_ACTOR_HMAC_SECRET", "q" * 32)
    by = await _city(db_session, "Минск")
    eligible = await _recipient(db_session, by)
    no_city = await _recipient(db_session, None)
    ru = await _recipient(db_session, await _ru_city(db_session))
    ids = await fetch_audience_telegram_ids(db_session, "clients", segment=SEGMENT_DORMANT)
    assert eligible in ids
    assert no_city not in ids
    assert ru not in ids
