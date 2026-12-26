"""Конкурс Glide x JUSTSKATE.BY: регистрация, шансы, дедлайн, билеты."""

from __future__ import annotations

import csv
import io
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from src.application.giveaway import (
    GiveawayError,
    admin_list_entries,
    confirm_story,
    disqualify_entry,
    export_tickets,
    get_giveaway_state,
    register_instagram,
    reject_idea,
    restore_entry,
    submit_idea,
    unconfirm_story,
)
from src.application.giveaway_miniapp_banner import miniapp_giveaway_banner_participation

MINSK = timezone(timedelta(hours=3))
START = datetime(2026, 12, 20, 0, 0, tzinfo=MINSK)
END = datetime(2027, 1, 22, 23, 59, 59, tzinfo=MINSK)
DURING = datetime(2026, 12, 25, 12, 0, tzinfo=MINSK)
AFTER = datetime(2027, 1, 23, 0, 0, tzinfo=MINSK)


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
    created_at: datetime | None = None,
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
            INSERT INTO hockey_picks (match_id, player_key, side, picked_at, created_at)
            VALUES (:mid, :k, 'home', :picked, :created)
            """
        ),
        {
            "mid": mid,
            "k": telegram_id,
            "picked": picked_at,
            "created": created_at or picked_at,
        },
    )
    await db_session.commit()


@pytest.fixture
def contest_window(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIVEAWAY_STARTS_AT", START.isoformat())
    # CI has no .env, so pin the client bot name that referral links are built from.
    monkeypatch.setenv("CLIENT_BOT_USERNAME", "glideclub_bot")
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
    assert state["max_chances"] is None
    assert state["base_chances"] == 1
    assert state["base_max_chances"] == 6
    assert state["referral"]["cap"] is None
    assert "startapp=giveaway_ref_" in (state["referral_link"] or "")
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
async def test_kk_completed_game_adds_one_chance_once(db_session, contest_window) -> None:
    tid = _tid()
    cid = await _client(db_session, telegram_id=tid)
    await register_instagram(db_session, client_id=cid, telegram_id=tid, raw_nick="kk.player", now=DURING)
    await _kk_pick(db_session, telegram_id=tid, picked_at=DURING, status="final")
    state = await get_giveaway_state(db_session, client_id=cid, telegram_id=tid, now=DURING)
    assert state["tasks"]["kk"]["done"] is True
    assert state["chances"] == 2
    again = await get_giveaway_state(db_session, client_id=cid, telegram_id=tid, now=DURING)
    assert again["chances"] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("match_status", ["scheduled", "review", "final"])
async def test_kk_pick_in_window_counts_before_match_ends(db_session, contest_window, match_status) -> None:
    tid = _tid()
    cid = await _client(db_session, telegram_id=tid)
    await register_instagram(db_session, client_id=cid, telegram_id=tid, raw_nick="kk.wait", now=DURING)
    await _kk_pick(db_session, telegram_id=tid, picked_at=DURING, status=match_status)
    state = await get_giveaway_state(db_session, client_id=cid, telegram_id=tid, now=DURING)
    assert state["tasks"]["kk"]["done"] is True
    assert state["chances"] == 2
    again = await get_giveaway_state(db_session, client_id=cid, telegram_id=tid, now=DURING)
    assert again["chances"] == 2


@pytest.mark.asyncio
async def test_kk_pick_on_cancelled_match_does_not_count(db_session, contest_window) -> None:
    tid = _tid()
    cid = await _client(db_session, telegram_id=tid)
    await register_instagram(db_session, client_id=cid, telegram_id=tid, raw_nick="kk.cancel", now=DURING)
    await _kk_pick(db_session, telegram_id=tid, picked_at=DURING, status="cancelled")
    state = await get_giveaway_state(db_session, client_id=cid, telegram_id=tid, now=DURING)
    assert state["tasks"]["kk"]["done"] is False
    assert state["chances"] == 1


@pytest.mark.asyncio
async def test_kk_pick_before_start_does_not_count(db_session, contest_window) -> None:
    other = _tid()
    oid = await _client(db_session, telegram_id=other, name="Old")
    await register_instagram(db_session, client_id=oid, telegram_id=other, raw_nick="kk.old", now=DURING)
    await _kk_pick(
        db_session,
        telegram_id=other,
        picked_at=START - timedelta(days=2),
        status="scheduled",
    )
    old = await get_giveaway_state(db_session, client_id=oid, telegram_id=other, now=DURING)
    assert old["tasks"]["kk"]["done"] is False
    assert old["chances"] == 1


@pytest.mark.asyncio
async def test_admin_story_confirm_and_unconfirm(db_session, contest_window) -> None:
    tid = _tid()
    cid = await _client(db_session, telegram_id=tid)
    await register_instagram(db_session, client_id=cid, telegram_id=tid, raw_nick="story.fan", now=DURING)
    confirmed = await confirm_story(db_session, instagram="@Story.Fan", admin_telegram_id=99, now=DURING)
    assert confirmed["telegram_id"] == tid
    assert confirmed["chances"] == 2
    state = await get_giveaway_state(db_session, client_id=cid, telegram_id=tid, now=DURING)
    assert state["tasks"]["story"]["done"] is True
    assert state["chances"] == 2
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
    assert closed["chances"] == 2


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
    row = next(item for item in report["participants"] if item["instagram"] == "late.export")
    assert row["kk"] is True
    assert row["chances"] == 2
    assert row["ticket_to"] - row["ticket_from"] + 1 == 2


@pytest.mark.asyncio
async def test_admin_story_confirm_and_unconfirm_after_deadline(db_session, contest_window) -> None:
    tid = _tid()
    cid = await _client(db_session, telegram_id=tid)
    await register_instagram(db_session, client_id=cid, telegram_id=tid, raw_nick="late.story", now=DURING)
    confirmed = await confirm_story(db_session, instagram="late.story", admin_telegram_id=7, now=AFTER)
    assert confirmed["chances"] == 2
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
    assert report["participant_count"] >= 2
    assert report["ticket_count"] == sum(p["chances"] for p in report["participants"])
    rows = {row["instagram"]: row for row in report["participants"]}
    assert rows["aaa.one"]["chances"] == 1
    assert rows["aaa.one"]["ticket_to"] - rows["aaa.one"]["ticket_from"] + 1 == 1
    assert rows["bbb.two"]["chances"] == 3
    assert rows["bbb.two"]["ticket_from"] == rows["aaa.one"]["ticket_to"] + 1
    assert rows["bbb.two"]["ticket_to"] == rows["bbb.two"]["ticket_from"] + 2
    assert rows["bbb.two"]["kk"] is True
    assert rows["bbb.two"]["story"] is True
    csv_text = report["csv"]
    header = csv_text.splitlines()[0]
    assert "telegram_id" in header
    assert "rink_subscribed" in header
    assert "going_done" in header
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


@pytest.mark.asyncio
async def test_family_members_with_same_client_register_independently(db_session, contest_window) -> None:
    owner_tid, member_tid = _tid(), _tid()
    cid = await _client(db_session, telegram_id=owner_tid, name="Owner")
    owner = await register_instagram(
        db_session, client_id=cid, telegram_id=owner_tid, raw_nick="owner.ice", now=DURING
    )
    member = await register_instagram(
        db_session, client_id=cid, telegram_id=member_tid, raw_nick="member.ice", now=DURING
    )
    assert owner["instagram"] == "owner.ice"
    assert member["instagram"] == "member.ice"
    owner_state = await get_giveaway_state(db_session, client_id=cid, telegram_id=owner_tid, now=DURING)
    member_state = await get_giveaway_state(db_session, client_id=cid, telegram_id=member_tid, now=DURING)
    assert owner_state["instagram"] == "owner.ice"
    assert member_state["instagram"] == "member.ice"


@pytest.mark.asyncio
async def test_kk_keeps_credit_when_pick_changes_after_deadline(db_session, contest_window) -> None:
    tid = _tid()
    cid = await _client(db_session, telegram_id=tid)
    await register_instagram(db_session, client_id=cid, telegram_id=tid, raw_nick="repick.fan", now=DURING)
    await _kk_pick(
        db_session,
        telegram_id=tid,
        picked_at=AFTER,
        created_at=DURING,
        status="final",
        finalized_at=AFTER,
    )
    closed = await get_giveaway_state(db_session, client_id=cid, telegram_id=tid, now=AFTER)
    assert closed["tasks"]["kk"]["done"] is True
    assert closed["chances"] == 2


@pytest.mark.asyncio
async def test_export_credits_kk_in_one_batch_after_repick(db_session, contest_window) -> None:
    tid = _tid()
    cid = await _client(db_session, telegram_id=tid)
    await register_instagram(db_session, client_id=cid, telegram_id=tid, raw_nick="batch.export", now=DURING)
    await _kk_pick(
        db_session,
        telegram_id=tid,
        picked_at=AFTER,
        created_at=DURING,
        status="final",
        finalized_at=AFTER,
    )
    report = await export_tickets(db_session, now=AFTER)
    row = next(item for item in report["participants"] if item["instagram"] == "batch.export")
    assert row["kk"] is True
    assert row["chances"] == 2
    assert "referrals" in report["csv"].splitlines()[0]


@pytest.mark.asyncio
async def test_story_lock_blocks_nick_change_even_if_row_races(db_session, contest_window) -> None:
    tid = _tid()
    cid = await _client(db_session, telegram_id=tid)
    await register_instagram(db_session, client_id=cid, telegram_id=tid, raw_nick="locked.nick", now=DURING)
    await confirm_story(db_session, instagram="locked.nick", admin_telegram_id=1, now=DURING)
    with pytest.raises(GiveawayError) as err:
        await register_instagram(db_session, client_id=cid, telegram_id=tid, raw_nick="other.nick", now=DURING)
    assert err.value.status == 409
    state = await get_giveaway_state(db_session, client_id=cid, telegram_id=tid, now=DURING)
    assert state["instagram"] == "locked.nick"


@pytest.mark.asyncio
async def test_referral_counts_once_without_cap_and_rejects_self(db_session, contest_window) -> None:
    owner_tid = _tid()
    owner_id = await _client(db_session, telegram_id=owner_tid, name="Owner")
    owner = await register_instagram(
        db_session, client_id=owner_id, telegram_id=owner_tid, raw_nick="invite.owner", now=DURING
    )
    assert owner["chances"] == 1

    self_state = await register_instagram(
        db_session,
        client_id=owner_id,
        telegram_id=owner_tid,
        raw_nick="invite.owner",
        now=DURING,
        ref=owner_tid,
    )
    assert self_state["referrals_count"] == 0

    friend_tids = []
    friend_ids = []
    for i in range(6):
        ftid = _tid()
        friend_tids.append(ftid)
        fid = await _client(db_session, telegram_id=ftid, name=f"F{i}")
        friend_ids.append(fid)
        await register_instagram(
            db_session,
            client_id=fid,
            telegram_id=ftid,
            raw_nick=f"friend.{i}",
            now=DURING,
            ref=owner_tid,
        )

    late_tid = _tid()
    missing = await register_instagram(
        db_session,
        client_id=await _client(db_session, telegram_id=late_tid, name="Late"),
        telegram_id=late_tid,
        raw_nick="no.inviter",
        now=DURING,
        ref=1,
    )
    assert missing["registered"] is True

    state = await get_giveaway_state(db_session, client_id=owner_id, telegram_id=owner_tid, now=DURING)
    assert state["referrals_count"] == 6
    assert state["referral_chances"] == 6
    assert state["chances"] == 7
    assert state["tasks"]["invite"]["done"] is True
    assert state["tasks"]["invite"]["cap"] is None

    again = await register_instagram(
        db_session,
        client_id=friend_ids[0],
        telegram_id=friend_tids[0],
        raw_nick="friend.0",
        now=DURING,
        ref=owner_tid,
    )
    assert again["instagram"] == "friend.0"
    state2 = await get_giveaway_state(db_session, client_id=owner_id, telegram_id=owner_tid, now=DURING)
    assert state2["referrals_count"] == 6

    report = await export_tickets(db_session, now=DURING)
    row = next(item for item in report["participants"] if item["instagram"] == "invite.owner")
    assert row["referrals"] == 6
    assert row["chances"] == 7
    assert row["ticket_to"] - row["ticket_from"] + 1 == 7


@pytest.mark.asyncio
async def test_first_post_race_returns_own_row_or_taken_nick(db_session, contest_window, monkeypatch) -> None:
    tid = _tid()
    cid = await _client(db_session, telegram_id=tid)
    await register_instagram(db_session, client_id=cid, telegram_id=tid, raw_nick="race.owner", now=DURING)

    other_tid = _tid()
    other_id = await _client(db_session, telegram_id=other_tid, name="Other")
    await register_instagram(
        db_session, client_id=other_id, telegram_id=other_tid, raw_nick="race.taken", now=DURING
    )

    import src.application.giveaway as gw

    real_lookup = gw._entry_by_telegram
    calls = {"n": 0}

    async def _miss_once(session, telegram_id):
        calls["n"] += 1
        if calls["n"] == 1:
            return None
        return await real_lookup(session, telegram_id)

    monkeypatch.setattr(gw, "_entry_by_telegram", _miss_once)
    same = await register_instagram(
        db_session, client_id=cid, telegram_id=tid, raw_nick="race.othernick", now=DURING
    )
    assert same["instagram"] == "race.owner"

    calls["n"] = 0
    newbie_tid = _tid()
    newbie_id = await _client(db_session, telegram_id=newbie_tid, name="New")
    with pytest.raises(GiveawayError) as err:
        await register_instagram(
            db_session, client_id=newbie_id, telegram_id=newbie_tid, raw_nick="race.taken", now=DURING
        )
    assert err.value.status == 409


@pytest.mark.asyncio
async def test_disqualified_excluded_from_export_and_referrals(db_session, contest_window) -> None:
    owner_tid, friend_tid = _tid(), _tid()
    owner_id = await _client(db_session, telegram_id=owner_tid, name="Owner")
    friend_id = await _client(db_session, telegram_id=friend_tid, name="Friend")
    await register_instagram(
        db_session, client_id=owner_id, telegram_id=owner_tid, raw_nick="ban.owner", now=DURING
    )
    await register_instagram(
        db_session,
        client_id=friend_id,
        telegram_id=friend_tid,
        raw_nick="ban.friend",
        now=DURING,
        ref=owner_tid,
    )
    before = await get_giveaway_state(db_session, client_id=owner_id, telegram_id=owner_tid, now=DURING)
    assert before["referrals_count"] == 1
    assert before["chances"] == 2

    banned = await disqualify_entry(db_session, instagram="@Ban.Friend", now=DURING)
    assert banned["already"] is False
    after = await get_giveaway_state(db_session, client_id=owner_id, telegram_id=owner_tid, now=DURING)
    assert after["referrals_count"] == 0
    assert after["chances"] == 1

    report = await export_tickets(db_session, now=DURING)
    nicks = {row["instagram"] for row in report["participants"]}
    assert "ban.owner" in nicks
    assert "ban.friend" not in nicks
    owner_row = next(row for row in report["participants"] if row["instagram"] == "ban.owner")
    csv_text = report["csv"]
    assert "ban.friend" not in csv_text
    assert owner_row["referrals"] == 0
    header = csv_text.splitlines()[0]
    assert "registered_at" in header
    assert "referred_by_nick" in header

    restored = await restore_entry(db_session, instagram="ban.friend")
    assert restored["already"] is False
    back = await get_giveaway_state(db_session, client_id=owner_id, telegram_id=owner_tid, now=DURING)
    assert back["referrals_count"] == 1
    report2 = await export_tickets(db_session, now=DURING)
    friend_row = next(row for row in report2["participants"] if row["instagram"] == "ban.friend")
    assert friend_row["referred_by_nick"] == "ban.owner"
    assert friend_row["registered_at"]


@pytest.mark.asyncio
async def test_nick_change_race_on_taken_nick_returns_conflict(db_session, contest_window, monkeypatch) -> None:
    """Участник меняет ник на чужой, и чужая запись появилась уже после проверки: это конфликт, а не успех."""
    tid = _tid()
    cid = await _client(db_session, telegram_id=tid)
    await register_instagram(db_session, client_id=cid, telegram_id=tid, raw_nick="edit.owner", now=DURING)

    other_tid = _tid()
    other_id = await _client(db_session, telegram_id=other_tid, name="Other")
    await register_instagram(
        db_session, client_id=other_id, telegram_id=other_tid, raw_nick="edit.taken", now=DURING
    )

    import src.application.giveaway as gw

    real_by_nick = gw._entry_by_nick

    async def _miss_nick(session, nick):
        return None

    monkeypatch.setattr(gw, "_entry_by_nick", _miss_nick)
    with pytest.raises(GiveawayError) as err:
        await register_instagram(db_session, client_id=cid, telegram_id=tid, raw_nick="edit.taken", now=DURING)
    assert err.value.status == 409
    monkeypatch.setattr(gw, "_entry_by_nick", real_by_nick)
    state = await get_giveaway_state(db_session, client_id=cid, telegram_id=tid, now=DURING)
    assert state["instagram"] == "edit.owner"


async def _arena(db_session) -> int:
    city_row = (await db_session.execute(text("SELECT id FROM cities LIMIT 1"))).first()
    if city_row is None:
        city_id = int(
            (
                await db_session.execute(
                    text("INSERT INTO cities (name) VALUES ('TestCity') RETURNING id")
                )
            ).scalar_one()
        )
    else:
        city_id = int(city_row[0])
    arena_id = int(
        (
            await db_session.execute(
                text("INSERT INTO arenas (city_id, name) VALUES (:cid, :name) RETURNING id"),
                {"cid": city_id, "name": f"Arena {uuid.uuid4().hex[:8]}"},
            )
        ).scalar_one()
    )
    await db_session.commit()
    return arena_id


async def _ice_session(db_session, *, arena_id: int, starts_at: datetime) -> int:
    ends_at = starts_at + timedelta(minutes=60)
    sid = int(
        (
            await db_session.execute(
                text(
                    """
                    INSERT INTO ice_sessions (
                        arena_id, kind, starts_at_utc, ends_at_utc,
                        local_date, starts_at_local, ends_at_local, currency_code, status
                    )
                    VALUES (
                        :aid, 'public_skate', :s, :e,
                        :d, :sl, :el, 'BYN', 'active'
                    )
                    RETURNING id
                    """
                ),
                {
                    "aid": arena_id,
                    "s": starts_at,
                    "e": ends_at,
                    "d": starts_at.date(),
                    "sl": starts_at.time().replace(tzinfo=None),
                    "el": ends_at.time().replace(tzinfo=None),
                },
            )
        ).scalar_one()
    )
    await db_session.commit()
    return sid


@pytest.mark.asyncio
async def test_rink_subscription_adds_one_chance_while_active(db_session, contest_window) -> None:
    tid = _tid()
    cid = await _client(db_session, telegram_id=tid, name="Sub")
    arena_id = await _arena(db_session)
    await register_instagram(db_session, client_id=cid, telegram_id=tid, raw_nick="rink.sub", now=DURING)

    before = await get_giveaway_state(db_session, client_id=cid, telegram_id=tid, now=DURING)
    assert before["rink_subscribed"] is False
    assert before["tasks"]["rink_sub"]["done"] is False
    assert before["chances"] == 1

    await db_session.execute(
        text(
            """
            INSERT INTO client_ice_watches (
                client_id, telegram_id, arena_id, watch_kind, filter_json, active, created_at
            )
            VALUES (:cid, :tid, :aid, 'sessions', '{}'::jsonb, true, :ts)
            """
        ),
        {"cid": cid, "tid": tid, "aid": arena_id, "ts": DURING},
    )
    await db_session.commit()

    active = await get_giveaway_state(db_session, client_id=cid, telegram_id=tid, now=DURING)
    assert active["rink_subscribed"] is True
    assert active["tasks"]["rink_sub"]["done"] is True
    assert active["chances"] == 2

    await db_session.execute(
        text("UPDATE client_ice_watches SET active = false WHERE telegram_id = :tid"),
        {"tid": tid},
    )
    await db_session.commit()

    unsub = await get_giveaway_state(db_session, client_id=cid, telegram_id=tid, now=DURING)
    assert unsub["rink_subscribed"] is False
    assert unsub["chances"] == 1

    # Watch created after deadline does not count
    await db_session.execute(
        text("UPDATE client_ice_watches SET active = true, created_at = :ts WHERE telegram_id = :tid"),
        {"tid": tid, "ts": AFTER},
    )
    await db_session.commit()
    late = await get_giveaway_state(db_session, client_id=cid, telegram_id=tid, now=AFTER)
    assert late["rink_subscribed"] is False
    assert late["chances"] == 1


@pytest.mark.asyncio
async def test_going_mark_adds_one_chance_once_even_for_past_session(db_session, contest_window) -> None:
    tid = _tid()
    cid = await _client(db_session, telegram_id=tid, name="Go")
    arena_id = await _arena(db_session)
    s1 = await _ice_session(db_session, arena_id=arena_id, starts_at=DURING)
    s2 = await _ice_session(db_session, arena_id=arena_id, starts_at=DURING + timedelta(days=1))
    await register_instagram(db_session, client_id=cid, telegram_id=tid, raw_nick="go.fan", now=DURING)

    # Mark two sessions — still strictly +1
    await db_session.execute(
        text(
            """
            INSERT INTO ice_session_goings (client_id, ice_session_id, created_at)
            VALUES (:cid, :s1, :ts), (:cid, :s2, :ts)
            """
        ),
        {"cid": cid, "s1": s1, "s2": s2, "ts": DURING},
    )
    await db_session.commit()

    # Check after deadline when sessions are already in the past — still counts!
    state = await get_giveaway_state(db_session, client_id=cid, telegram_id=tid, now=AFTER)
    assert state["going_done"] is True
    assert state["tasks"]["going"]["done"] is True
    assert state["chances"] == 2

    # If user cancels both marks, ticket is removed
    await db_session.execute(text("DELETE FROM ice_session_goings WHERE client_id = :cid"), {"cid": cid})
    await db_session.commit()
    cleared = await get_giveaway_state(db_session, client_id=cid, telegram_id=tid, now=DURING)
    assert cleared["going_done"] is False
    assert cleared["chances"] == 1

    # Going mark created after deadline does not count
    await db_session.execute(
        text("INSERT INTO ice_session_goings (client_id, ice_session_id, created_at) VALUES (:cid, :s1, :ts)"),
        {"cid": cid, "s1": s1, "ts": AFTER},
    )
    await db_session.commit()
    late = await get_giveaway_state(db_session, client_id=cid, telegram_id=tid, now=AFTER)
    assert late["going_done"] is False
    assert late["chances"] == 1


@pytest.mark.asyncio
async def test_all_base_tasks_plus_unlimited_friends_and_export_columns(db_session, contest_window) -> None:
    tid = _tid()
    cid = await _client(db_session, telegram_id=tid, name="Max")
    arena_id = await _arena(db_session)
    sid = await _ice_session(db_session, arena_id=arena_id, starts_at=DURING)
    await register_instagram(db_session, client_id=cid, telegram_id=tid, raw_nick="max.fourteen", now=DURING)

    # +1 rink sub
    await db_session.execute(
        text(
            """
            INSERT INTO client_ice_watches (
                client_id, telegram_id, arena_id, watch_kind, filter_json, active, created_at
            )
            VALUES (:cid, :tid, :aid, 'sessions', '{}'::jsonb, true, :ts)
            """
        ),
        {"cid": cid, "tid": tid, "aid": arena_id, "ts": DURING},
    )
    # +1 going
    await db_session.execute(
        text("INSERT INTO ice_session_goings (client_id, ice_session_id, created_at) VALUES (:cid, :sid, :ts)"),
        {"cid": cid, "sid": sid, "ts": DURING},
    )
    await db_session.commit()

    # +1 kk
    await _kk_pick(db_session, telegram_id=tid, picked_at=DURING, status="final")

    # +5 referrals (5 friends, no cap)
    for i in range(5):
        ftid = _tid()
        fid = await _client(db_session, telegram_id=ftid, name=f"MaxF{i}")
        await register_instagram(
            db_session, client_id=fid, telegram_id=ftid, raw_nick=f"max.f{i}", now=DURING, ref=tid
        )

    await submit_idea(db_session, telegram_id=tid, raw_idea="Добавьте поиск по времени", now=DURING)
    # +1 story
    story_res = await confirm_story(db_session, instagram="max.fourteen", admin_telegram_id=1, now=DURING)
    assert story_res["chances"] == 11

    state = await get_giveaway_state(db_session, client_id=cid, telegram_id=tid, now=DURING)
    assert state["chances"] == 11
    assert state["max_chances"] is None
    assert state["base_chances"] == 6
    assert state["tasks"]["idea"]["done"] is True
    assert sum(task["chances"] for task in state["tasks"].values()) == 11
    banner = await miniapp_giveaway_banner_participation(db_session, telegram_id=tid, now=DURING)
    assert banner["tickets_count"] == 11
    admin = await admin_list_entries(db_session, query="max.fourteen", now=DURING)
    assert admin["items"][0]["chances"] == 11
    assert sum(admin["items"][0]["tasks"].values()) == 11
    assert admin["items"][0]["tasks"]["idea"] == 1
    assert admin["summary"]["tickets"] == 16
    assert state["rink_subscribed"] is True
    assert state["going_done"] is True
    assert state["tasks"]["kk"]["done"] is True
    assert state["tasks"]["story"]["done"] is True
    assert state["tasks"]["invite"]["done"] is True

    report = await export_tickets(db_session, now=DURING)
    row = next(item for item in report["participants"] if item["instagram"] == "max.fourteen")
    assert row["rink_subscribed"] is True
    assert row["going_done"] is True
    assert row["kk"] is True
    assert row["story"] is True
    assert row["referrals"] == 5
    assert row["idea"] is True
    assert row["chances"] == 11
    assert row["ticket_to"] - row["ticket_from"] + 1 == 11
    csv_rows = {r["instagram"]: r for r in csv.DictReader(io.StringIO(report["csv"]))}
    assert csv_rows["max.fourteen"]["idea"] == "1"
    assert csv_rows["max.fourteen"]["chances"] == "11"
    assert csv_rows["max.f0"]["idea"] == "0"
    assert report["ticket_count"] == 16
    assert (await unconfirm_story(db_session, instagram="max.fourteen", now=DURING))["chances"] == 10


@pytest.mark.asyncio
async def test_going_mark_counts_for_linked_family_profile(db_session, contest_window) -> None:
    parent_tid = _tid()
    parent_cid = await _client(db_session, telegram_id=parent_tid)
    child_row = await db_session.execute(
        text(
            """
            INSERT INTO clients (first_name, telegram_id, is_sandbox)
            VALUES ('ChildProfile', NULL, false)
            RETURNING id
            """
        )
    )
    child_cid = int(child_row.scalar_one())
    await db_session.execute(
        text(
            """
            INSERT INTO client_profile_links (account_telegram_id, profile_client_id, role, is_default)
            VALUES (:tid, :child_cid, 'child', false)
            """
        ),
        {"tid": parent_tid, "child_cid": child_cid},
    )
    arena_id = await _arena(db_session)
    sid = await _ice_session(db_session, arena_id=arena_id, starts_at=DURING)
    await db_session.commit()

    await register_instagram(
        db_session, client_id=parent_cid, telegram_id=parent_tid, raw_nick="@family.skate", now=DURING
    )
    await db_session.execute(
        text("INSERT INTO ice_session_goings (client_id, ice_session_id, created_at) VALUES (:cid, :sid, :ts)"),
        {"cid": child_cid, "sid": sid, "ts": DURING},
    )
    await db_session.commit()

    state = await get_giveaway_state(db_session, client_id=parent_cid, telegram_id=parent_tid, now=DURING)
    assert state["going_done"] is True
    assert state["chances"] == 2

    report = await export_tickets(db_session, now=DURING)
    row = next(item for item in report["participants"] if item["instagram"] == "family.skate")
    assert row["going_done"] is True
    assert row["chances"] == 2


async def _admin_going(db_session, nick: str, now: datetime) -> bool:
    listed = await admin_list_entries(db_session, query=nick, now=now)
    item = next(i for i in listed["items"] if i["instagram"] == nick)
    return bool(item["tasks"]["going"])


async def _export_going(db_session, nick: str, now: datetime) -> bool:
    report = await export_tickets(db_session, now=now)
    row = next(item for item in report["participants"] if item["instagram"] == nick)
    return bool(row["going_done"])


@pytest.mark.asyncio
async def test_going_mark_survives_session_delete(db_session, contest_window) -> None:
    tid = _tid()
    cid = await _client(db_session, telegram_id=tid, name="Ttl")
    arena_id = await _arena(db_session)
    sid = await _ice_session(db_session, arena_id=arena_id, starts_at=DURING)
    await register_instagram(db_session, client_id=cid, telegram_id=tid, raw_nick="ttl.going", now=DURING)
    await db_session.execute(
        text("INSERT INTO ice_session_goings (client_id, ice_session_id, created_at) VALUES (:cid, :sid, :ts)"),
        {"cid": cid, "sid": sid, "ts": DURING},
    )
    await db_session.commit()

    # TTL cleanup / re-parse / admin removes the session itself
    await db_session.execute(text("DELETE FROM ice_sessions WHERE id = :sid"), {"sid": sid})
    await db_session.commit()

    left = (
        await db_session.execute(
            text("SELECT ice_session_id FROM ice_session_goings WHERE client_id = :cid"), {"cid": cid}
        )
    ).all()
    assert len(left) == 1
    assert left[0][0] is None

    state = await get_giveaway_state(db_session, client_id=cid, telegram_id=tid, now=DURING + timedelta(days=20))
    assert state["going_done"] is True
    assert state["chances"] == 2
    assert await _admin_going(db_session, "ttl.going", DURING + timedelta(days=20)) is True
    assert await _export_going(db_session, "ttl.going", DURING + timedelta(days=20)) is True


@pytest.mark.asyncio
async def test_going_ask_counts_when_going_row_already_gone(db_session, contest_window) -> None:
    tid = _tid()
    cid = await _client(db_session, telegram_id=tid, name="Ask")
    arena_id = await _arena(db_session)
    sid = await _ice_session(db_session, arena_id=arena_id, starts_at=DURING - timedelta(days=2))
    await register_instagram(db_session, client_id=cid, telegram_id=tid, raw_nick="ask.going", now=DURING)

    before = await get_giveaway_state(db_session, client_id=cid, telegram_id=tid, now=DURING)
    assert before["going_done"] is False

    # Like Gaevsky: the session was cleaned up and cascaded the going row away,
    # but the post-session question stayed (ice_session_id set to NULL).
    await db_session.execute(
        text(
            """
            INSERT INTO ice_going_asks (client_id, ice_session_id, arena_id, status, went, created_at, sent_at)
            VALUES (:cid, :sid, :aid, 'done', true, :ts, :ts)
            """
        ),
        {"cid": cid, "sid": sid, "aid": arena_id, "ts": DURING - timedelta(days=2)},
    )
    await db_session.execute(text("DELETE FROM ice_sessions WHERE id = :sid"), {"sid": sid})
    await db_session.commit()
    assert (
        await db_session.execute(
            text("SELECT COUNT(*) FROM ice_session_goings WHERE client_id = :cid"), {"cid": cid}
        )
    ).scalar_one() == 0

    state = await get_giveaway_state(db_session, client_id=cid, telegram_id=tid, now=DURING)
    assert state["going_done"] is True
    assert state["tasks"]["going"]["done"] is True
    assert state["chances"] == 2
    assert await _admin_going(db_session, "ask.going", DURING) is True
    assert await _export_going(db_session, "ask.going", DURING) is True

    # Question created after the deadline does not count
    await db_session.execute(
        text("UPDATE ice_going_asks SET created_at = :ts WHERE client_id = :cid"), {"cid": cid, "ts": AFTER}
    )
    await db_session.commit()
    late = await get_giveaway_state(db_session, client_id=cid, telegram_id=tid, now=AFTER)
    assert late["going_done"] is False
    assert await _admin_going(db_session, "ask.going", AFTER) is False


@pytest.mark.asyncio
async def test_cancelled_future_going_mark_stays_uncredited(db_session, contest_window) -> None:
    tid = _tid()
    cid = await _client(db_session, telegram_id=tid, name="Cancel")
    arena_id = await _arena(db_session)
    sid = await _ice_session(db_session, arena_id=arena_id, starts_at=DURING + timedelta(days=1))
    await register_instagram(db_session, client_id=cid, telegram_id=tid, raw_nick="cancel.going", now=DURING)
    await db_session.execute(
        text("INSERT INTO ice_session_goings (client_id, ice_session_id, created_at) VALUES (:cid, :sid, :ts)"),
        {"cid": cid, "sid": sid, "ts": DURING},
    )
    await db_session.commit()
    marked = await get_giveaway_state(db_session, client_id=cid, telegram_id=tid, now=DURING)
    assert marked["going_done"] is True

    # User taps «Я иду» again before the session: the row goes away and no question was ever sent
    await db_session.execute(
        text("DELETE FROM ice_session_goings WHERE client_id = :cid AND ice_session_id = :sid"),
        {"cid": cid, "sid": sid},
    )
    await db_session.commit()
    cleared = await get_giveaway_state(db_session, client_id=cid, telegram_id=tid, now=DURING)
    assert cleared["going_done"] is False
    assert cleared["chances"] == 1
    assert await _admin_going(db_session, "cancel.going", DURING) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", ["", "   \n", "ок", "+++", "+" * 15, "я" * 14, "я" * 1001, "а" * 15 + "\x00"])
async def test_invalid_idea(db_session, contest_window, raw) -> None:
    tid = _tid()
    cid = await _client(db_session, telegram_id=tid)
    await register_instagram(db_session, client_id=cid, telegram_id=tid, raw_nick="idea.invalid", now=DURING)
    with pytest.raises(GiveawayError) as exc:
        await submit_idea(db_session, telegram_id=tid, raw_idea=raw, now=DURING)
    assert exc.value.status == 400
    state = await get_giveaway_state(db_session, client_id=cid, telegram_id=tid, now=DURING)
    assert state["chances"] == 1


@pytest.mark.asyncio
async def test_idea_rejection_retry_and_stale_action(db_session, contest_window) -> None:
    tid = _tid()
    cid = await _client(db_session, telegram_id=tid)
    nick = "idea.retry"
    await register_instagram(db_session, client_id=cid, telegram_id=tid, raw_nick=nick, now=DURING)
    first = await submit_idea(db_session, telegram_id=tid, raw_idea="  Покажи  \n  цены на лёд  ", now=DURING)
    assert first["chances"] == 2
    assert first["base_chances"] == 2
    assert first["tasks"]["idea"] == {"done": True, "chances": 1, "rejected": False}
    duplicate = await submit_idea(db_session, telegram_id=tid, raw_idea="Ещё одно предложение", now=DURING)
    assert duplicate["chances"] == 2
    item = (await admin_list_entries(db_session, query=nick, now=DURING))["items"][0]
    assert item["idea"]["text"] == "Покажи цены на лёд"
    action = dict(entry_id=item["id"], idea_id=item["idea"]["id"], admin_telegram_id=42)
    result = await reject_idea(db_session, **action, now=DURING)
    assert result == {"telegram_id": tid, "can_retry": True}
    state = await get_giveaway_state(db_session, client_id=cid, telegram_id=tid, now=DURING)
    assert state["chances"] == 1
    assert state["tasks"]["idea"]["rejected"] is True
    assert not state["tasks"]["idea"]["done"]
    report = await export_tickets(db_session, now=DURING)
    assert report["ticket_count"] == 1
    assert report["participants"][0]["idea"] is False

    second = await submit_idea(db_session, telegram_id=tid, raw_idea="я" * 15, now=DURING)
    assert second["chances"] == 2
    assert second["tasks"]["idea"]["rejected"] is False
    with pytest.raises(GiveawayError, match="уже не активна"):
        await reject_idea(db_session, **action, now=DURING)
    rows = (await db_session.execute(
        text("SELECT body, rejected_at, rejected_by FROM glide_giveaway_ideas WHERE entry_id = :id ORDER BY id"),
        {"id": item["id"]},
    )).all()
    assert rows == [("Покажи цены на лёд", DURING, 42), ("я" * 15, None, None)]
    assert (await export_tickets(db_session, now=DURING))["ticket_count"] == 2


@pytest.mark.asyncio
async def test_idea_deadline_and_ban(db_session, contest_window) -> None:
    tid = _tid()
    cid = await _client(db_session, telegram_id=tid)
    nick = "idea.deadline"
    await register_instagram(db_session, client_id=cid, telegram_id=tid, raw_nick=nick, now=DURING)
    for now in (START - timedelta(seconds=1), AFTER):
        with pytest.raises(GiveawayError):
            await submit_idea(db_session, telegram_id=tid, raw_idea="я" * 15, now=now)
    state = await submit_idea(db_session, telegram_id=tid, raw_idea="я" * 1000, now=END)
    assert state["chances"] == 2
    await disqualify_entry(db_session, instagram=nick, now=END)
    assert (await export_tickets(db_session, now=AFTER))["ticket_count"] == 0
    with pytest.raises(GiveawayError, match="приостановили"):
        await submit_idea(db_session, telegram_id=tid, raw_idea="я" * 15, now=END)
    await restore_entry(db_session, instagram=nick)
    item = (await admin_list_entries(db_session, query=nick, now=AFTER))["items"][0]
    result = await reject_idea(
        db_session, entry_id=item["id"], idea_id=item["idea"]["id"], admin_telegram_id=51, now=AFTER
    )
    assert result["can_retry"] is False
    assert (await export_tickets(db_session, now=AFTER))["ticket_count"] == 1
    with pytest.raises(GiveawayError, match="закончился"):
        await submit_idea(db_session, telegram_id=tid, raw_idea="я" * 15, now=AFTER)
