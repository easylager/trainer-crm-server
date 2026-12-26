"""Конкурс Glide x JUSTSKATE.BY: вход по Instagram-нику, шансы и билеты."""

from __future__ import annotations

import csv
import io
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.trainer_invite_links import normalize_client_bot_username
from src.shared.config import Settings
from src.shared.rate_limit import RateLimiter

MINSK = timezone(timedelta(hours=3))
JOIN_CHANCES = 1
RINK_SUB_CHANCES = 1
GOING_CHANCES = 1
KK_CHANCES = 1
STORY_CHANCES = 1
IDEA_CHANCES = 1
REFERRAL_CHANCES = 1
# Друзей можно приглашать сколько угодно: потолка нет, поэтому и общего максимума билетов нет.
REFERRAL_CAP = None
BASE_MAX_CHANCES = JOIN_CHANCES + RINK_SUB_CHANCES + GOING_CHANCES + KK_CHANCES + STORY_CHANCES + IDEA_CHANCES
PARTICIPANT_COUNT_VISIBLE_FROM = 20
NICK_POST_LIMIT = 5
NICK_POST_WINDOW_SEC = 60.0
IDEA_POST_LIMIT = 5
IDEA_POST_WINDOW_SEC = 60.0

_idea_post_limiter = RateLimiter(IDEA_POST_LIMIT, IDEA_POST_WINDOW_SEC)
_nick_post_limiter = RateLimiter(NICK_POST_LIMIT, NICK_POST_WINDOW_SEC)

_NICK_RE = re.compile(r"^[a-z0-9._]{1,30}$")
_IG_HOSTS = {"instagram.com", "www.instagram.com"}
_RESERVED_IG_PATHS = {
    "p",
    "reel",
    "reels",
    "stories",
    "explore",
    "tv",
    "accounts",
    "direct",
    "about",
    "legal",
}
_LATEST_IDEA = """
    LEFT JOIN glide_giveaway_ideas i ON i.id = (
        SELECT id FROM glide_giveaway_ideas WHERE entry_id = e.id ORDER BY id DESC LIMIT 1
    )
"""
_ENTRY_SELECT = """
    SELECT e.id, e.client_id, e.telegram_id, e.instagram_nick, e.registered_at,
           e.kk_credited_at, e.story_confirmed_at, e.referred_by_telegram_id, e.disqualified_at,
           i.rejected_at AS idea_rejected_at,
           (i.id IS NOT NULL AND i.rejected_at IS NULL) AS idea
    FROM glide_giveaway_entries e
""" + _LATEST_IDEA

_CLOSED = "Розыгрыш уже закончился"
_NOT_STARTED = "Розыгрыш ещё не начался."
_EMPTY_NICK = "Напиши свой ник в Instagram."
_BAD_NICK = "В нике можно английские буквы, цифры, точку и подчёркивание. Пример: @anna.skate"
_TAKEN = "Этот ник уже участвует в розыгрыше. Если это твой Instagram, открой розыгрыш с того же Telegram, с которого вступал."
_LOCKED = "Ник уже нельзя менять: сторис засчитана"
_NOT_FOUND = "Такого участника нет"


class GiveawayError(ValueError):
    def __init__(self, message: str, *, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _parse_dt(raw: str) -> datetime:
    value = (raw or "").strip()
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=MINSK)
    return dt


def contest_window(settings: Settings | None = None) -> tuple[datetime, datetime]:
    cfg = settings or Settings()
    return _parse_dt(cfg.giveaway_starts_at), _parse_dt(cfg.giveaway_ends_at)


def contest_phase(now: datetime, settings: Settings | None = None) -> str:
    starts, ends = contest_window(settings)
    current = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    if current < starts:
        return "upcoming"
    if current > ends:
        return "ended"
    return "open"


def normalize_instagram_nick(raw: str) -> str:
    if not (raw or "").strip():
        raise GiveawayError(_EMPTY_NICK)
    value = (raw or "").strip().lower()
    value = value.replace(" ", "")
    if value.startswith("@"):
        value = value[1:]
    if "instagram.com" in value:
        candidate = value
        if "://" not in candidate:
            candidate = "https://" + candidate.lstrip("@")
        parsed = urlparse(candidate)
        host = (parsed.hostname or "").lower()
        if host in _IG_HOSTS:
            parts = [p for p in parsed.path.split("/") if p]
            value = parts[0] if parts else ""
        else:
            value = value.split("instagram.com/", 1)[-1]
    value = value.split("?", 1)[0].split("#", 1)[0].strip("/")
    if value.startswith("@"):
        value = value[1:]
    if value in _RESERVED_IG_PATHS:
        raise GiveawayError(_BAD_NICK)
    if not _NICK_RE.match(value) or value.startswith(".") or value.endswith(".") or ".." in value:
        raise GiveawayError(_BAD_NICK)
    return value


def chances_for(
    *,
    registered: bool,
    rink_subscribed: bool = False,
    going_done: bool = False,
    kk: bool = False,
    story: bool = False,
    idea: bool = False,
    referrals: int = 0,
) -> int:
    if not registered:
        return 0
    total = JOIN_CHANCES
    if rink_subscribed:
        total += RINK_SUB_CHANCES
    if going_done:
        total += GOING_CHANCES
    if kk:
        total += KK_CHANCES
    if story:
        total += STORY_CHANCES
    if idea:
        total += IDEA_CHANCES
    total += max(int(referrals), 0) * REFERRAL_CHANCES
    return total


def reset_nick_post_limiter_for_tests() -> None:
    global _nick_post_limiter
    _nick_post_limiter = RateLimiter(NICK_POST_LIMIT, NICK_POST_WINDOW_SEC)


def nick_post_allowed(telegram_id: int) -> bool:
    return _nick_post_limiter.check_and_consume(int(telegram_id))


def idea_post_allowed(telegram_id: int) -> bool:
    return _idea_post_limiter.check_and_consume(telegram_id)


def referral_start_param(telegram_id: int) -> str:
    return f"giveaway_ref_{int(telegram_id)}"


def referral_link(telegram_id: int, settings: Settings | None = None) -> str | None:
    cfg = settings or Settings()
    bot = normalize_client_bot_username(cfg.client_bot_username)
    if not bot:
        return None
    return f"https://t.me/{bot}?startapp={referral_start_param(telegram_id)}"


def _aware(now: datetime | None) -> datetime:
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        return current.replace(tzinfo=timezone.utc)
    return current


def _require_open(now: datetime) -> None:
    phase = contest_phase(now)
    if phase == "upcoming":
        raise GiveawayError(_NOT_STARTED, status=409)
    if phase == "ended":
        raise GiveawayError(_CLOSED, status=409)


def _require_started(now: datetime) -> None:
    if contest_phase(now) == "upcoming":
        raise GiveawayError(_NOT_STARTED, status=409)


def _parse_ref(raw: int | str | None) -> int | None:
    if raw is None or raw == "":
        return None
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


async def _entry_by_telegram(session: AsyncSession, telegram_id: int) -> dict[str, Any] | None:
    row = (
        await session.execute(
            text(_ENTRY_SELECT + " WHERE telegram_id = :tid"),
            {"tid": int(telegram_id)},
        )
    ).mappings().first()
    return dict(row) if row else None


async def _entry_by_nick(session: AsyncSession, nick: str) -> dict[str, Any] | None:
    row = (
        await session.execute(
            text(_ENTRY_SELECT + " WHERE instagram_nick = :nick"),
            {"nick": nick},
        )
    ).mappings().first()
    return dict(row) if row else None


async def _participant_count(session: AsyncSession) -> int:
    n = (
        await session.execute(
            text("SELECT COUNT(*) FROM glide_giveaway_entries WHERE disqualified_at IS NULL")
        )
    ).scalar_one()
    return int(n or 0)


async def _referral_count(session: AsyncSession, telegram_id: int) -> int:
    n = (
        await session.execute(
            text(
                """
                SELECT COUNT(*) FROM glide_giveaway_entries
                WHERE referred_by_telegram_id = :tid
                  AND disqualified_at IS NULL
                """
            ),
            {"tid": int(telegram_id)},
        )
    ).scalar_one()
    return int(n or 0)


async def _has_rink_subscription(session: AsyncSession, telegram_id: int, ends: datetime) -> bool:
    row = (
        await session.execute(
            text(
                """
                SELECT 1
                FROM client_ice_watches
                WHERE telegram_id = :tid
                  AND active = true
                  AND created_at <= :ends
                LIMIT 1
                """
            ),
            {"tid": int(telegram_id), "ends": ends},
        )
    ).first()
    return row is not None


async def _has_going_mark(
    session: AsyncSession,
    client_id: int,
    telegram_id: int,
    ends: datetime,
) -> bool:
    row = (
        await session.execute(
            text(
                """
                SELECT 1
                WHERE EXISTS (
                  SELECT 1 FROM ice_session_goings g
                  WHERE g.created_at <= :ends
                    AND (
                      g.client_id = :cid
                      OR g.client_id IN (
                        SELECT l.profile_client_id
                        FROM client_profile_links l
                        WHERE l.account_telegram_id = :tid
                      )
                    )
                )
                   OR EXISTS (
                  SELECT 1 FROM ice_going_asks k
                  WHERE k.created_at <= :ends
                    AND (
                      k.client_id = :cid
                      OR k.client_id IN (
                        SELECT l.profile_client_id
                        FROM client_profile_links l
                        WHERE l.account_telegram_id = :tid
                      )
                    )
                )
                """
            ),
            {"cid": int(client_id), "tid": int(telegram_id), "ends": ends},
        )
    ).first()
    return row is not None


async def _has_completed_kk_game(session: AsyncSession, telegram_id: int, starts: datetime, ends: datetime) -> bool:
    row = (
        await session.execute(
            text(
                """
                SELECT 1
                FROM hockey_picks p
                JOIN hockey_matches m ON m.id = p.match_id
                WHERE p.player_key = :tid
                  AND m.status <> 'cancelled'
                  AND LEAST(p.created_at, p.picked_at) >= :starts
                  AND LEAST(p.created_at, p.picked_at) <= :ends
                LIMIT 1
                """
            ),
            {"tid": int(telegram_id), "starts": starts, "ends": ends},
        )
    ).first()
    return row is not None


async def _credit_kk_if_needed(
    session: AsyncSession,
    entry: dict[str, Any],
    *,
    now: datetime,
) -> dict[str, Any]:
    if entry.get("kk_credited_at") is not None:
        return entry
    if contest_phase(now) == "upcoming":
        return entry
    starts, ends = contest_window()
    if not await _has_completed_kk_game(session, int(entry["telegram_id"]), starts, ends):
        return entry
    await session.execute(
        text(
            """
            UPDATE glide_giveaway_entries
            SET kk_credited_at = :now
            WHERE id = :id AND kk_credited_at IS NULL
            """
        ),
        {"now": now, "id": int(entry["id"])},
    )
    await session.commit()
    refreshed = await _entry_by_telegram(session, int(entry["telegram_id"]))
    return refreshed or entry


async def _credit_kk_batch(session: AsyncSession, *, now: datetime) -> None:
    if contest_phase(now) == "upcoming":
        return
    starts, ends = contest_window()
    await session.execute(
        text(
            """
            UPDATE glide_giveaway_entries
            SET kk_credited_at = :now
            WHERE kk_credited_at IS NULL
              AND EXISTS (
                SELECT 1
                FROM hockey_picks p
                JOIN hockey_matches m ON m.id = p.match_id
                WHERE p.player_key = glide_giveaway_entries.telegram_id
                  AND m.status <> 'cancelled'
                  AND LEAST(p.created_at, p.picked_at) >= :starts
                  AND LEAST(p.created_at, p.picked_at) <= :ends
              )
            """
        ),
        {"now": now, "starts": starts, "ends": ends},
    )
    await session.commit()


def _referral_payload(*, telegram_id: int, registered: bool, referrals: int) -> dict[str, Any]:
    credited = max(int(referrals), 0) if registered else 0
    return {
        "count": referrals if registered else 0,
        "credited": credited,
        "cap": REFERRAL_CAP,
        "link": referral_link(telegram_id),
    }


def _state_payload(
    entry: dict[str, Any] | None,
    *,
    now: datetime,
    participant_count: int,
    telegram_id: int,
    referrals: int,
    rink_subscribed: bool,
    going_done: bool,
) -> dict[str, Any]:
    starts, ends = contest_window()
    phase = contest_phase(now)
    registered = entry is not None
    kk = bool(entry and entry.get("kk_credited_at"))
    story = bool(entry and entry.get("story_confirmed_at"))
    idea = bool(entry and entry["idea"])
    visible_count = participant_count if participant_count >= PARTICIPANT_COUNT_VISIBLE_FROM else None
    can_edit = bool(registered and phase == "open" and not story)
    referral = _referral_payload(telegram_id=telegram_id, registered=registered, referrals=referrals)
    base_done = chances_for(
        registered=registered,
        rink_subscribed=rink_subscribed,
        going_done=going_done,
        kk=kk,
        story=story,
        idea=idea,
    )
    return {
        "phase": phase,
        "open": phase == "open",
        "ended": phase == "ended",
        "starts_at": starts.isoformat(),
        "ends_at": ends.isoformat(),
        "registered": registered,
        "instagram": entry["instagram_nick"] if entry else None,
        "can_edit_nick": can_edit,
        "chances": base_done + referral["credited"] * REFERRAL_CHANCES,
        "max_chances": None,
        "base_chances": base_done,
        "base_max_chances": BASE_MAX_CHANCES,
        "participant_count": visible_count,
        "participant_count_raw": participant_count,
        "referral": referral,
        "referrals_count": referral["count"],
        "referral_chances": referral["credited"],
        "referral_link": referral["link"],
        "rink_subscribed": rink_subscribed,
        "going_done": going_done,
        "disqualified": bool(entry and entry.get("disqualified_at")),
        "tasks": {
            "join": {"done": registered, "chances": JOIN_CHANCES},
            "rink_sub": {"done": rink_subscribed, "chances": RINK_SUB_CHANCES},
            "going": {"done": going_done, "chances": GOING_CHANCES},
            "kk": {"done": kk, "chances": KK_CHANCES},
            "story": {"done": story, "chances": STORY_CHANCES},
            "idea": {
                "done": idea,
                "chances": IDEA_CHANCES,
                "rejected": bool(entry and entry["idea_rejected_at"]),
            },
            "invite": {
                "done": registered and referral["credited"] > 0,
                "chances": referral["credited"] * REFERRAL_CHANCES,
                "per_friend": REFERRAL_CHANCES,
                "count": referral["count"],
                "credited": referral["credited"],
                "cap": REFERRAL_CAP,
            },
        },
    }


async def get_giveaway_state(
    session: AsyncSession,
    *,
    client_id: int,
    telegram_id: int,
    now: datetime | None = None,
) -> dict[str, Any]:
    current = _aware(now)
    _, ends = contest_window()
    entry = await _entry_by_telegram(session, telegram_id)
    if entry is not None:
        entry = await _credit_kk_if_needed(session, entry, now=current)
    count = await _participant_count(session)
    referrals = await _referral_count(session, telegram_id) if entry is not None else 0
    effective_client_id = int(entry["client_id"]) if entry is not None else int(client_id)
    rink_subscribed = (
        await _has_rink_subscription(session, telegram_id, ends) if entry is not None else False
    )
    going_done = (
        await _has_going_mark(session, effective_client_id, telegram_id, ends) if entry is not None else False
    )
    payload = _state_payload(
        entry,
        now=current,
        participant_count=count,
        telegram_id=telegram_id,
        referrals=referrals,
        rink_subscribed=rink_subscribed,
        going_done=going_done,
    )
    payload["telegram_id"] = int(telegram_id)
    return payload


async def _resolve_referrer(
    session: AsyncSession,
    *,
    telegram_id: int,
    ref: int | str | None,
) -> int | None:
    ref_tid = _parse_ref(ref)
    if ref_tid is None or ref_tid == int(telegram_id):
        return None
    inviter = await _entry_by_telegram(session, ref_tid)
    if inviter is None or inviter.get("disqualified_at") is not None:
        return None
    return ref_tid


async def register_instagram(
    session: AsyncSession,
    *,
    client_id: int,
    telegram_id: int,
    raw_nick: str,
    now: datetime | None = None,
    ref: int | str | None = None,
) -> dict[str, Any]:
    current = _aware(now)
    _require_open(current)
    nick = normalize_instagram_nick(raw_nick)
    entry = await _entry_by_telegram(session, telegram_id)
    taken = await _entry_by_nick(session, nick)
    if taken is not None and int(taken["telegram_id"]) != int(telegram_id):
        raise GiveawayError(_TAKEN, status=409)
    try:
        if entry is None:
            referred_by = await _resolve_referrer(session, telegram_id=telegram_id, ref=ref)
            await session.execute(
                text(
                    """
                    INSERT INTO glide_giveaway_entries (
                        client_id, telegram_id, instagram_nick, registered_at, referred_by_telegram_id
                    )
                    VALUES (:cid, :tid, :nick, :now, :ref)
                    """
                ),
                {
                    "cid": int(client_id),
                    "tid": int(telegram_id),
                    "nick": nick,
                    "now": current,
                    "ref": referred_by,
                },
            )
        else:
            if entry.get("story_confirmed_at") is not None and entry["instagram_nick"] != nick:
                raise GiveawayError(_LOCKED, status=409)
            result = await session.execute(
                text(
                    """
                    UPDATE glide_giveaway_entries
                    SET instagram_nick = :nick
                    WHERE telegram_id = :tid AND story_confirmed_at IS NULL
                    """
                ),
                {"nick": nick, "tid": int(telegram_id)},
            )
            if int(result.rowcount or 0) == 0:
                raise GiveawayError(_LOCKED, status=409)
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        existing = await _entry_by_telegram(session, telegram_id)
        if entry is None and existing is not None:
            return await get_giveaway_state(
                session, client_id=client_id, telegram_id=telegram_id, now=current
            )
        raise GiveawayError(_TAKEN, status=409) from exc
    return await get_giveaway_state(session, client_id=client_id, telegram_id=telegram_id, now=current)


async def submit_idea(
    session: AsyncSession,
    *,
    telegram_id: int,
    raw_idea: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    body = " ".join(raw_idea.split())
    if not 15 <= len(body) <= 1000:
        raise GiveawayError("Напиши от 15 до 1000 символов.")
    if "\x00" in body or not any(char.isalnum() for char in body):
        raise GiveawayError("Расскажи словами, что ты хочешь улучшить в Glide.")

    # Сериализуем отправку с баном. Уникальный индекс защищает и от параллельных повторов.
    entry = (
        await session.execute(
            text("""
                SELECT id, client_id, disqualified_at FROM glide_giveaway_entries
                WHERE telegram_id = :tid FOR UPDATE
            """),
            {"tid": telegram_id},
        )
    ).mappings().first()
    current = _aware(now)
    try:
        _require_open(current)
        if entry is None:
            raise GiveawayError("Сначала укажи свой ник в Instagram выше и вступи в розыгрыш.", status=409)
        if entry["disqualified_at"] is not None:
            raise GiveawayError("Твоё участие приостановили.", status=409)
    except GiveawayError:
        await session.rollback()
        raise
    await session.execute(
        text("""
            INSERT INTO glide_giveaway_ideas (entry_id, body, submitted_at)
            VALUES (:entry_id, :body, :now)
            ON CONFLICT (entry_id) WHERE rejected_at IS NULL DO NOTHING
        """),
        {"entry_id": entry["id"], "body": body, "now": current},
    )
    await session.commit()
    return await get_giveaway_state(
        session, client_id=entry["client_id"], telegram_id=telegram_id, now=current
    )


async def reject_idea(
    session: AsyncSession,
    *,
    entry_id: int,
    idea_id: int,
    admin_telegram_id: int,
    now: datetime | None = None,
) -> dict[str, Any]:
    current = _aware(now)
    row = (
        await session.execute(
            text("""
                UPDATE glide_giveaway_ideas i
                SET rejected_at = :now, rejected_by = :admin
                FROM glide_giveaway_entries e
                WHERE i.entry_id = e.id AND e.id = :entry_id AND i.id = :idea_id
                  AND i.rejected_at IS NULL
                RETURNING e.telegram_id, e.disqualified_at
            """),
            {"entry_id": entry_id, "idea_id": idea_id, "admin": admin_telegram_id, "now": current},
        )
    ).mappings().first()
    await session.commit()
    if row is None:
        raise GiveawayError("Эта идея уже не активна. Обнови список.", status=409)
    return {
        "telegram_id": row["telegram_id"],
        "can_retry": row["disqualified_at"] is None and contest_phase(current) == "open",
    }


async def _entry_chances(session: AsyncSession, entry: dict[str, Any]) -> int:
    _, ends = contest_window()
    tid = int(entry["telegram_id"])
    cid = int(entry["client_id"])
    referrals = await _referral_count(session, tid)
    rink_subscribed = await _has_rink_subscription(session, tid, ends)
    going_done = await _has_going_mark(session, cid, tid, ends)
    return chances_for(
        registered=True,
        rink_subscribed=rink_subscribed,
        going_done=going_done,
        kk=entry.get("kk_credited_at") is not None,
        story=entry.get("story_confirmed_at") is not None,
        idea=entry["idea"],
        referrals=referrals,
    )


async def confirm_story(
    session: AsyncSession,
    *,
    instagram: str,
    admin_telegram_id: int,
    now: datetime | None = None,
) -> dict[str, Any]:
    current = _aware(now)
    _require_started(current)
    nick = normalize_instagram_nick(instagram)
    entry = await _entry_by_nick(session, nick)
    if entry is None:
        raise GiveawayError(_NOT_FOUND, status=404)
    if entry.get("disqualified_at") is not None:
        raise GiveawayError("Участник в бане: сначала разбаньте, чтобы засчитать сторис", status=409)
    entry = await _credit_kk_if_needed(session, entry, now=current)
    already = entry.get("story_confirmed_at") is not None
    if not already:
        await session.execute(
            text(
                """
                UPDATE glide_giveaway_entries
                SET story_confirmed_at = :now, story_confirmed_by = :admin
                WHERE id = :id AND story_confirmed_at IS NULL
                """
            ),
            {"now": current, "admin": int(admin_telegram_id), "id": int(entry["id"])},
        )
        await session.commit()
        entry = await _entry_by_nick(session, nick) or entry
    return {
        "telegram_id": int(entry["telegram_id"]),
        "instagram": entry["instagram_nick"],
        "already": already,
        "chances": await _entry_chances(session, {**entry, "story_confirmed_at": entry.get("story_confirmed_at") or current}),
        "notify": not already,
    }


async def unconfirm_story(
    session: AsyncSession,
    *,
    instagram: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    current = _aware(now)
    _require_started(current)
    nick = normalize_instagram_nick(instagram)
    entry = await _entry_by_nick(session, nick)
    if entry is None:
        raise GiveawayError(_NOT_FOUND, status=404)
    entry = await _credit_kk_if_needed(session, entry, now=current)
    await session.execute(
        text(
            """
            UPDATE glide_giveaway_entries
            SET story_confirmed_at = NULL, story_confirmed_by = NULL
            WHERE id = :id
            """
        ),
        {"id": int(entry["id"])},
    )
    await session.commit()
    entry = await _entry_by_nick(session, nick) or entry
    return {
        "telegram_id": int(entry["telegram_id"]),
        "instagram": entry["instagram_nick"],
        "chances": await _entry_chances(session, entry),
    }


async def export_tickets(session: AsyncSession, *, now: datetime | None = None) -> dict[str, Any]:
    current = _aware(now)
    _, ends = contest_window()
    await _credit_kk_batch(session, now=current)

    entries = (
        await session.execute(
            text(_ADMIN_SELECT + " WHERE e.disqualified_at IS NULL ORDER BY e.registered_at ASC, e.id ASC"),
            {"ends": ends},
        )
    ).mappings()
    participants: list[dict[str, Any]] = []
    next_ticket = 1
    for row in entries:
        rink_subscribed = bool(row["rink_subscribed"])
        going_done = bool(row["going_done"])
        kk = row["kk_credited_at"] is not None
        story = row["story_confirmed_at"] is not None
        referrals = int(row["referrals"] or 0)
        chances = chances_for(
            registered=True,
            rink_subscribed=rink_subscribed,
            going_done=going_done,
            kk=kk,
            story=story,
            idea=row["idea"],
            referrals=referrals,
        )
        ticket_from = next_ticket
        ticket_to = next_ticket + chances - 1
        next_ticket = ticket_to + 1
        registered_at = row["registered_at"]
        if registered_at is not None:
            if registered_at.tzinfo is None:
                registered_at = registered_at.replace(tzinfo=timezone.utc)
            registered_minsk = registered_at.astimezone(MINSK).strftime("%Y-%m-%d %H:%M:%S")
        else:
            registered_minsk = ""
        participants.append(
            {
                "telegram_id": int(row["telegram_id"]),
                "instagram": row["instagram_nick"],
                "join": True,
                "rink_subscribed": rink_subscribed,
                "going_done": going_done,
                "kk": kk,
                "story": story,
                "idea": row["idea"],
                "referrals": referrals,
                "registered_at": registered_minsk,
                "referred_by_nick": row["referred_by_nick"] or "",
                "chances": chances,
                "ticket_from": ticket_from,
                "ticket_to": ticket_to,
                "tickets": f"{ticket_from}-{ticket_to}" if ticket_from != ticket_to else str(ticket_from),
            }
        )
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "telegram_id",
            "instagram",
            "join",
            "rink_subscribed",
            "going_done",
            "kk",
            "story",
            "idea",
            "referrals",
            "registered_at",
            "referred_by_nick",
            "chances",
            "ticket_from",
            "ticket_to",
            "tickets",
        ]
    )
    for item in participants:
        writer.writerow(
            [
                item["telegram_id"],
                item["instagram"],
                int(item["join"]),
                int(item["rink_subscribed"]),
                int(item["going_done"]),
                int(item["kk"]),
                int(item["story"]),
                int(item["idea"]),
                item["referrals"],
                item["registered_at"],
                item["referred_by_nick"],
                item["chances"],
                item["ticket_from"],
                item["ticket_to"],
                item["tickets"],
            ]
        )
    ticket_count = next_ticket - 1 if participants else 0
    return {
        "participant_count": len(participants),
        "ticket_count": ticket_count,
        "participants": participants,
        "csv": buf.getvalue(),
    }


async def disqualify_entry(
    session: AsyncSession,
    *,
    instagram: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    current = _aware(now)
    nick = normalize_instagram_nick(instagram)
    entry = await _entry_by_nick(session, nick)
    if entry is None:
        raise GiveawayError(_NOT_FOUND, status=404)
    already = entry.get("disqualified_at") is not None
    if not already:
        await session.execute(
            text(
                """
                UPDATE glide_giveaway_entries
                SET disqualified_at = :now
                WHERE id = :id AND disqualified_at IS NULL
                """
            ),
            {"now": current, "id": int(entry["id"])},
        )
        await session.commit()
    return {
        "telegram_id": int(entry["telegram_id"]),
        "instagram": entry["instagram_nick"],
        "already": already,
    }


async def restore_entry(
    session: AsyncSession,
    *,
    instagram: str,
) -> dict[str, Any]:
    nick = normalize_instagram_nick(instagram)
    entry = await _entry_by_nick(session, nick)
    if entry is None:
        raise GiveawayError(_NOT_FOUND, status=404)
    already = entry.get("disqualified_at") is None
    if not already:
        await session.execute(
            text(
                """
                UPDATE glide_giveaway_entries
                SET disqualified_at = NULL
                WHERE id = :id
                """
            ),
            {"id": int(entry["id"])},
        )
        await session.commit()
    return {
        "telegram_id": int(entry["telegram_id"]),
        "instagram": entry["instagram_nick"],
        "already": already,
    }


ADMIN_FILTERS = ("all", "no_story", "story", "idea", "banned")
_ADMIN_LIST_LIMIT = 1000


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()
    return str(value)


def _admin_item(row: dict[str, Any]) -> dict[str, Any]:
    rink = bool(row["rink_subscribed"])
    going = bool(row["going_done"])
    kk = row["kk_credited_at"] is not None
    story = row["story_confirmed_at"] is not None
    referrals = int(row["referrals"] or 0)
    chances = chances_for(
        registered=True,
        rink_subscribed=rink,
        going_done=going,
        kk=kk,
        story=story,
        idea=row["idea"],
        referrals=referrals,
    )
    name = " ".join(
        part.strip()
        for part in (row.get("first_name") or "", row.get("last_name") or "")
        if part and part.strip()
    )
    return {
        "id": int(row["id"]),
        "telegram_id": int(row["telegram_id"]),
        "instagram": row["instagram_nick"],
        "instagram_url": f"https://instagram.com/{row['instagram_nick']}",
        "name": name or None,
        "telegram_username": (row.get("telegram_username") or "").lstrip("@") or None,
        "registered_at": _iso(row["registered_at"]),
        "story_confirmed_at": _iso(row["story_confirmed_at"]),
        "disqualified_at": _iso(row["disqualified_at"]),
        "story": story,
        "idea": (
            {"id": row["idea_id"], "text": row["idea_text"], "active": row["idea"]}
            if row["idea_id"] is not None
            else None
        ),
        "banned": row["disqualified_at"] is not None,
        "chances": chances,
        "tasks": {
            "join": JOIN_CHANCES,
            "rink_sub": RINK_SUB_CHANCES if rink else 0,
            "going": GOING_CHANCES if going else 0,
            "kk": KK_CHANCES if kk else 0,
            "story": STORY_CHANCES if story else 0,
            "idea": IDEA_CHANCES if row["idea"] else 0,
            "referrals": referrals,
        },
        "referred_by_nick": row.get("referred_by_nick") or None,
    }


_ADMIN_SELECT = """
    SELECT e.id, e.client_id, e.telegram_id, e.instagram_nick, e.registered_at,
           e.kk_credited_at, e.story_confirmed_at, e.disqualified_at,
           i.id AS idea_id, i.body AS idea_text,
           (i.id IS NOT NULL AND i.rejected_at IS NULL) AS idea,
           c.first_name, c.last_name, c.telegram_username,
           inv.instagram_nick AS referred_by_nick,
           EXISTS (
             SELECT 1 FROM client_ice_watches w
             WHERE w.telegram_id = e.telegram_id
               AND w.active = true
               AND w.created_at <= :ends
           ) AS rink_subscribed,
           (
             EXISTS (
               SELECT 1 FROM ice_session_goings g
               WHERE g.created_at <= :ends
                 AND (
                   g.client_id = e.client_id
                   OR g.client_id IN (
                     SELECT l.profile_client_id
                     FROM client_profile_links l
                     WHERE l.account_telegram_id = e.telegram_id
                   )
                 )
             )
             OR EXISTS (
               SELECT 1 FROM ice_going_asks k
               WHERE k.created_at <= :ends
                 AND (
                   k.client_id = e.client_id
                   OR k.client_id IN (
                     SELECT l.profile_client_id
                     FROM client_profile_links l
                     WHERE l.account_telegram_id = e.telegram_id
                   )
                 )
             )
           ) AS going_done,
           (
             SELECT COUNT(*) FROM glide_giveaway_entries r
             WHERE r.referred_by_telegram_id = e.telegram_id
               AND r.disqualified_at IS NULL
           ) AS referrals
    FROM glide_giveaway_entries e
    LEFT JOIN clients c ON c.id = e.client_id
    LEFT JOIN glide_giveaway_entries inv ON inv.telegram_id = e.referred_by_telegram_id
""" + _LATEST_IDEA


async def admin_summary(session: AsyncSession, *, now: datetime | None = None) -> dict[str, Any]:
    current = _aware(now)
    await _credit_kk_batch(session, now=current)
    report = await export_tickets(session, now=current)
    row = (
        await session.execute(
            text(
                """
                SELECT COUNT(*) AS total,
                       COUNT(*) FILTER (WHERE disqualified_at IS NOT NULL) AS banned,
                       COUNT(*) FILTER (WHERE disqualified_at IS NULL AND story_confirmed_at IS NOT NULL) AS stories,
                       COUNT(*) FILTER (WHERE disqualified_at IS NULL AND referred_by_telegram_id IS NOT NULL) AS invited,
                       COUNT(*) FILTER (
                         WHERE disqualified_at IS NULL AND EXISTS (
                           SELECT 1 FROM glide_giveaway_ideas i
                           WHERE i.entry_id = glide_giveaway_entries.id AND i.rejected_at IS NULL
                         )
                       ) AS ideas
                FROM glide_giveaway_entries
                """
            )
        )
    ).mappings().one()
    starts, ends = contest_window()
    return {
        "entries_total": int(row["total"] or 0),
        "participants": int(report["participant_count"]),
        "tickets": int(report["ticket_count"]),
        "stories": int(row["stories"] or 0),
        "invited": int(row["invited"] or 0),
        "banned": int(row["banned"] or 0),
        "ideas": int(row["ideas"] or 0),
        "phase": contest_phase(current),
        "starts_at": starts.isoformat(),
        "ends_at": ends.isoformat(),
    }


async def admin_list_entries(
    session: AsyncSession,
    *,
    query: str | None = None,
    status: str = "all",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Участники для админки: поиск и фильтр, плюс сводка."""
    current = _aware(now)
    if status not in ADMIN_FILTERS:
        raise GiveawayError("Неизвестный фильтр", status=400)
    await _credit_kk_batch(session, now=current)
    _, ends = contest_window()
    where: list[str] = []
    params: dict[str, Any] = {"ends": ends, "limit": _ADMIN_LIST_LIMIT}
    if status == "no_story":
        where.append("e.disqualified_at IS NULL AND e.story_confirmed_at IS NULL")
    elif status == "story":
        where.append("e.disqualified_at IS NULL AND e.story_confirmed_at IS NOT NULL")
    elif status == "idea":
        where.append(
            "e.disqualified_at IS NULL AND EXISTS ("
            "SELECT 1 FROM glide_giveaway_ideas ai WHERE ai.entry_id = e.id AND ai.rejected_at IS NULL)"
        )
    elif status == "banned":
        where.append("e.disqualified_at IS NOT NULL")
    q = (query or "").strip().lstrip("@").lower()
    if q:
        q = q.replace("https://", "").replace("http://", "")
        if "instagram.com/" in q:
            q = q.split("instagram.com/", 1)[1]
        q = q.split("?", 1)[0].strip("/")
        escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        params["like"] = f"%{escaped}%"
        clause = (
            "LOWER(e.instagram_nick) LIKE :like ESCAPE '\\'"
            " OR LOWER(COALESCE(c.telegram_username, '')) LIKE :like ESCAPE '\\'"
            " OR LOWER(COALESCE(c.first_name, '') || ' ' || COALESCE(c.last_name, '')) LIKE :like ESCAPE '\\'"
        )
        if q.isdigit():
            params["tid"] = int(q) if len(q) < 19 else -1
            clause += " OR e.telegram_id = :tid"
        where.append("(" + clause + ")")
    sql = _ADMIN_SELECT
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY e.registered_at DESC, e.id DESC LIMIT :limit"
    rows = (await session.execute(text(sql), params)).mappings().all()
    return {
        "items": [_admin_item(dict(r)) for r in rows],
        "filter": status,
        "query": query or "",
        "summary": await admin_summary(session, now=current),
    }


async def _admin_entry(session: AsyncSession, where: str, params: dict[str, Any]) -> dict[str, Any]:
    _, ends = contest_window()
    row = (
        await session.execute(text(_ADMIN_SELECT + " WHERE " + where), {"ends": ends, **params})
    ).mappings().first()
    if row is None:
        raise GiveawayError(_NOT_FOUND, status=404)
    return _admin_item(dict(row))


async def admin_entry(session: AsyncSession, entry_id: int) -> dict[str, Any]:
    return await _admin_entry(session, "e.id = :id", {"id": int(entry_id)})


async def admin_entry_by_nick(session: AsyncSession, instagram: str) -> dict[str, Any]:
    return await _admin_entry(session, "e.instagram_nick = :nick", {"nick": normalize_instagram_nick(instagram)})


async def admin_entry_instagram(session: AsyncSession, entry_id: int) -> str:
    nick = (
        await session.execute(
            text("SELECT instagram_nick FROM glide_giveaway_entries WHERE id = :id"),
            {"id": int(entry_id)},
        )
    ).scalar_one_or_none()
    if nick is None:
        raise GiveawayError(_NOT_FOUND, status=404)
    return str(nick)
