"""Конкурс Glide x JUSTSKATE.BY: регистрация, шансы, дедлайн, билеты."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from src.application.giveaway import (
    GiveawayError,
    confirm_story,
    export_tickets,
    get_giveaway_state,
    register_instagram,
    unconfirm_story,
)

MINSK = timezone(timedelta(hours=3))
START = datetime(2026, 12, 20, 0, 0, tzinfo=MINSK)
END = datetime(2027, 1, 21, 23, 59, 59, tzinfo=MINSK)
DURING = datetime(2026, 12, 25, 12, 0, tzinfo=MINSK)
AFTER = datetime(2027, 1, 22, 0, 0, tzinfo=MINSK)


def _tid() -> int:
    return 7_820_000_000 + (uuid.uuid4().int % 1_000_000_000)


async def _client(db_session, *, telegram_id: int, name: str = "Give") -> int:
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


async def _kk_pick(
    db_session,
    *,
    telegram_id: int,
    picked_at: datetime,
    status: str = "final",
    finalized_at: datetime | None = None,
) -> None:
    await db_session.execute(
        text("INSERT INTO hockey_players (player_key, display_name) VALUES (:k, 'И') ON CONFLICT DO NOTHING"),
        {"k": telegram_id},
    )
    final = status == "final"
    mid = int(
        (
            await db_session.execute(
                text(
                    """
                    INSERT INTO hockey_matches (
                        source, source_match_id, home_team, away_team, starts_at, status,
                        home_score, away_score, decided_in, result_source, finalized_at
                    )
                    VALUES (
                        'hcdinamo', :sid, 'Динамо', 'СКА', :starts, :status,
                        :home_score, :away_score, :decided_in, :result_source, :finalized_at
                    )
                    RETURNING id
                    """
                ),
                {
                    "sid": f"gw-{uuid.uuid4().hex[:12]}",
                    "starts": picked_at,
                    "status": status,
                    "home_score": 3 if final else None,
                    "away_score": 2 if final else None,
                    "decided_in": "regulation" if final else None,
                    "result_source": "auto" if final else None,
                    "finalized_at": (finalized_at or picked_at) if final else None,
                },
            )
        ).scalar_one()
    )
    await db_session.execute(
        text(
            """
            INSERT INTO hockey_picks (match_id, player_key, side, picked_at)
            VALUES (:mid, :k, 'home', :picked)
            """
        ),
        {"mid": mid, "k": telegram_id, "picked": picked_at},
    )
    await db_session.commit()


@pytest.fixture
def contest_window(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIVEAWAY_STARTS_AT", START.isoformat())
    monkeypatch.setenv("GIVEAWAY_ENDS_AT", END.isoformat())


@pytest.mark.asyncio
async def test_register_gives_one_chance(db_session, contest_window) -> None:
    tid = _tid()
    cid = await _client(db_session, telegram_id=tid)
    state = await register_instagram(
        db_session, client_id=cid, telegram_id=tid, raw_nick="@Ice.Fan", now=DURING
    )
    assert state["registered"] is True
    assert state["instagram"] == "ice.fan"
    assert state["chances"] == 1
    assert state["max_chances"] == 6
    assert state["tasks"]["join"]["done"] is True
    assert state["tasks"]["kk"]["done"] is False
    assert state["tasks"]["story"]["done"] is False


@pytest.mark.asyncio
async def test_instagram_nick_is_unique(db_session, contest_window) -> None:
    a_tid, b_tid = _tid(), _tid()
    a = await _client(db_session, telegram_id=a_tid, name="A")
    b = await _client(db_session, telegram_id=b_tid, name="B")
    await register_instagram(db_session, client_id=a, telegram_id=a_tid, raw_nick="same.nick", now=DURING)
    with pytest.raises(GiveawayError) as err:
        await register_instagram(db_session, client_id=b, telegram_id=b_tid, raw_nick="@Same.Nick", now=DURING)
    assert err.value.status == 409


@pytest.mark.asyncio
async def test_can_fix_nick_until_story_confirmed(db_session, contest_window) -> None:
    tid = _tid()
    cid = await _client(db_session, telegram_id=tid)
    await register_instagram(db_session, client_id=cid, telegram_id=tid, raw_nick="typo.nick", now=DURING)
    state = await register_instagram(
        db_session, client_id=cid, telegram_id=tid, raw_nick="fixed.nick", now=DURING
    )
    assert state["instagram"] == "fixed.nick"
    await confirm_story(db_session, instagram="fixed.nick", admin_telegram_id=1, now=DURING)
    with pytest.raises(GiveawayError) as err:
        await register_instagram(db_session, client_id=cid, telegram_id=tid, raw_nick="again.nick", now=DURING)
    assert err.value.status == 409


@pytest.mark.asyncio
async def test_kk_completed_game_adds_two_chances_once(db_session, contest_window) -> None:
    tid = _tid()
    cid = await _client(db_session, telegram_id=tid)
    await register_instagram(db_session, client_id=cid, telegram_id=tid, raw_nick="kk.player", now=DURING)
    await _kk_pick(db_session, telegram_id=tid, picked_at=DURING, status="final")
    state = await get_giveaway_state(db_session, client_id=cid, telegram_id=tid, now=DURING)
    assert state["tasks"]["kk"]["done"] is True
    assert state["chances"] == 3
    again = await get_giveaway_state(db_session, client_id=cid, telegram_id=tid, now=DURING)
    assert again["chances"] == 3


@pytest.mark.asyncio
async def test_kk_unfinished_or_outside_window_does_not_count(db_session, contest_window) -> None:
    tid = _tid()
    cid = await _client(db_session, telegram_id=tid)
    await register_instagram(db_session, client_id=cid, telegram_id=tid, raw_nick="kk.wait", now=DURING)
    await _kk_pick(db_session, telegram_id=tid, picked_at=DURING, status="scheduled")
    state = await get_giveaway_state(db_session, client_id=cid, telegram_id=tid, now=DURING)
    assert state["tasks"]["kk"]["done"] is False
    assert state["chances"] == 1

    other = _tid()
    oid = await _client(db_session, telegram_id=other, name="Old")
    await register_instagram(db_session, client_id=oid, telegram_id=other, raw_nick="kk.old", now=DURING)
    await _kk_pick(
        db_session,
        telegram_id=other,
        picked_at=START - timedelta(days=2),
        status="final",
    )
    old = await get_giveaway_state(db_session, client_id=oid, telegram_id=other, now=DURING)
    assert old["tasks"]["kk"]["done"] is False


@pytest.mark.asyncio
async def test_admin_story_confirm_and_unconfirm(db_session, contest_window) -> None:
    tid = _tid()
    cid = await _client(db_session, telegram_id=tid)
    await register_instagram(db_session, client_id=cid, telegram_id=tid, raw_nick="story.fan", now=DURING)
    confirmed = await confirm_story(db_session, instagram="@Story.Fan", admin_telegram_id=99, now=DURING)
    assert confirmed["telegram_id"] == tid
    assert confirmed["chances"] == 4
    state = await get_giveaway_state(db_session, client_id=cid, telegram_id=tid, now=DURING)
    assert state["tasks"]["story"]["done"] is True
    assert state["chances"] == 4
    undone = await unconfirm_story(db_session, instagram="story.fan", now=DURING)
    assert undone["chances"] == 1
    state2 = await get_giveaway_state(db_session, client_id=cid, telegram_id=tid, now=DURING)
    assert state2["tasks"]["story"]["done"] is False


@pytest.mark.asyncio
async def test_deadline_closes_registration_and_accrual(db_session, contest_window) -> None:
    tid = _tid()
    cid = await _client(db_session, telegram_id=tid)
    with pytest.raises(GiveawayError) as err:
        await register_instagram(db_session, client_id=cid, telegram_id=tid, raw_nick="late.fan", now=AFTER)
    assert err.value.status == 409

    live_tid = _tid()
    live_id = await _client(db_session, telegram_id=live_tid, name="Live")
    await register_instagram(
        db_session, client_id=live_id, telegram_id=live_tid, raw_nick="live.fan", now=DURING
    )
    with pytest.raises(GiveawayError) as nick_err:
        await register_instagram(
            db_session, client_id=live_id, telegram_id=live_tid, raw_nick="live.fixed", now=AFTER
        )
    assert nick_err.value.status == 409

    await _kk_pick(db_session, telegram_id=live_tid, picked_at=AFTER, status="final")
    closed = await get_giveaway_state(db_session, client_id=live_id, telegram_id=live_tid, now=AFTER)
    assert closed["open"] is False
    assert closed["ended"] is True
    assert closed["instagram"] == "live.fan"
    assert closed["can_edit_nick"] is False
    assert closed["tasks"]["kk"]["done"] is False
    assert closed["chances"] == 1


@pytest.mark.asyncio
async def test_kk_credits_on_screen_after_deadline_if_pick_in_window(db_session, contest_window) -> None:
    tid = _tid()
    cid = await _client(db_session, telegram_id=tid)
    await register_instagram(db_session, client_id=cid, telegram_id=tid, raw_nick="late.screen", now=DURING)
    await _kk_pick(
        db_session,
        telegram_id=tid,
        picked_at=DURING,
        status="final",
        finalized_at=AFTER,
    )
    closed = await get_giveaway_state(db_session, client_id=cid, telegram_id=tid, now=AFTER)
    assert closed["ended"] is True
    assert closed["tasks"]["kk"]["done"] is True
    assert closed["chances"] == 3


@pytest.mark.asyncio
async def test_kk_credits_on_export_after_deadline_if_pick_in_window(db_session, contest_window) -> None:
    tid = _tid()
    cid = await _client(db_session, telegram_id=tid)
    await register_instagram(db_session, client_id=cid, telegram_id=tid, raw_nick="late.export", now=DURING)
    await _kk_pick(
        db_session,
        telegram_id=tid,
        picked_at=END,
        status="final",
        finalized_at=AFTER,
    )
    report = await export_tickets(db_session, now=AFTER)
    row = report["participants"][0]
    assert row["instagram"] == "late.export"
    assert row["kk"] is True
    assert row["chances"] == 3
    assert report["ticket_count"] == 3


@pytest.mark.asyncio
async def test_admin_story_confirm_and_unconfirm_after_deadline(db_session, contest_window) -> None:
    tid = _tid()
    cid = await _client(db_session, telegram_id=tid)
    await register_instagram(db_session, client_id=cid, telegram_id=tid, raw_nick="late.story", now=DURING)
    confirmed = await confirm_story(db_session, instagram="late.story", admin_telegram_id=7, now=AFTER)
    assert confirmed["chances"] == 4
    state = await get_giveaway_state(db_session, client_id=cid, telegram_id=tid, now=AFTER)
    assert state["tasks"]["story"]["done"] is True
    undone = await unconfirm_story(db_session, instagram="late.story", now=AFTER)
    assert undone["chances"] == 1
    state2 = await get_giveaway_state(db_session, client_id=cid, telegram_id=tid, now=AFTER)
    assert state2["tasks"]["story"]["done"] is False


@pytest.mark.asyncio
async def test_ticket_export_ranges_and_totals(db_session, contest_window) -> None:
    a_tid, b_tid = _tid(), _tid()
    a = await _client(db_session, telegram_id=a_tid, name="A")
    b = await _client(db_session, telegram_id=b_tid, name="B")
    await register_instagram(db_session, client_id=a, telegram_id=a_tid, raw_nick="aaa.one", now=DURING)
    await register_instagram(
        db_session, client_id=b, telegram_id=b_tid, raw_nick="bbb.two", now=DURING + timedelta(minutes=1)
    )
    await _kk_pick(db_session, telegram_id=b_tid, picked_at=DURING, status="final")
    await get_giveaway_state(db_session, client_id=b, telegram_id=b_tid, now=DURING)
    await confirm_story(db_session, instagram="bbb.two", admin_telegram_id=1, now=DURING)

    report = await export_tickets(db_session, now=DURING)
    assert report["participant_count"] == 2
    assert report["ticket_count"] == 7
    rows = {row["instagram"]: row for row in report["participants"]}
    assert rows["aaa.one"]["chances"] == 1
    assert rows["aaa.one"]["ticket_from"] == 1
    assert rows["aaa.one"]["ticket_to"] == 1
    assert rows["bbb.two"]["chances"] == 6
    assert rows["bbb.two"]["ticket_from"] == 2
    assert rows["bbb.two"]["ticket_to"] == 7
    assert rows["bbb.two"]["kk"] is True
    assert rows["bbb.two"]["story"] is True
    csv_text = report["csv"]
    assert "telegram_id" in csv_text
    assert "aaa.one" in csv_text
    assert str(b_tid) in csv_text


@pytest.mark.asyncio
async def test_participant_count_hidden_until_twenty(db_session, contest_window) -> None:
    tid = _tid()
    cid = await _client(db_session, telegram_id=tid)
    state = await register_instagram(
        db_session, client_id=cid, telegram_id=tid, raw_nick="solo.fan", now=DURING
    )
    assert state["participant_count"] is None
    assert state["participant_count_raw"] >= 1
