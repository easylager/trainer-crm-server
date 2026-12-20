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

from src.shared.config import Settings

MINSK = timezone(timedelta(hours=3))
JOIN_CHANCES = 1
KK_CHANCES = 2
STORY_CHANCES = 3
MAX_CHANCES = JOIN_CHANCES + KK_CHANCES + STORY_CHANCES
PARTICIPANT_COUNT_VISIBLE_FROM = 20

_NICK_RE = re.compile(r"^[a-z0-9._]{1,30}$")
_IG_HOSTS = {"instagram.com", "www.instagram.com"}

_CLOSED = "Конкурс уже закончился"
_NOT_STARTED = "Конкурс ещё не начался"
_BAD_NICK = "Проверь ник в Instagram: латиница, цифры, точка и подчёркивание"
_TAKEN = "Этот Instagram уже участвует"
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
    if not _NICK_RE.match(value) or value.startswith(".") or value.endswith(".") or ".." in value:
        raise GiveawayError(_BAD_NICK)
    return value


def chances_for(*, registered: bool, kk: bool, story: bool) -> int:
    total = 0
    if registered:
        total += JOIN_CHANCES
    if kk:
        total += KK_CHANCES
    if story:
        total += STORY_CHANCES
    return total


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


async def _entry_by_client(session: AsyncSession, client_id: int) -> dict[str, Any] | None:
    row = (
        await session.execute(
            text(
                """
                SELECT id, client_id, telegram_id, instagram_nick, registered_at,
                       kk_credited_at, story_confirmed_at
                FROM glide_giveaway_entries
                WHERE client_id = :cid
                """
            ),
            {"cid": int(client_id)},
        )
    ).mappings().first()
    return dict(row) if row else None


async def _entry_by_nick(session: AsyncSession, nick: str) -> dict[str, Any] | None:
    row = (
        await session.execute(
            text(
                """
                SELECT id, client_id, telegram_id, instagram_nick, registered_at,
                       kk_credited_at, story_confirmed_at
                FROM glide_giveaway_entries
                WHERE instagram_nick = :nick
                """
            ),
            {"nick": nick},
        )
    ).mappings().first()
    return dict(row) if row else None


async def _participant_count(session: AsyncSession) -> int:
    n = (await session.execute(text("SELECT COUNT(*) FROM glide_giveaway_entries"))).scalar_one()
    return int(n or 0)


async def _has_completed_kk_game(session: AsyncSession, telegram_id: int, starts: datetime, ends: datetime) -> bool:
    row = (
        await session.execute(
            text(
                """
                SELECT 1
                FROM hockey_picks p
                JOIN hockey_matches m ON m.id = p.match_id
                WHERE p.player_key = :tid
                  AND m.status = 'final'
                  AND p.picked_at >= :starts
                  AND p.picked_at <= :ends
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
    refreshed = await _entry_by_client(session, int(entry["client_id"]))
    return refreshed or entry


def _state_payload(entry: dict[str, Any] | None, *, now: datetime, participant_count: int) -> dict[str, Any]:
    starts, ends = contest_window()
    phase = contest_phase(now)
    registered = entry is not None
    kk = bool(entry and entry.get("kk_credited_at"))
    story = bool(entry and entry.get("story_confirmed_at"))
    visible_count = participant_count if participant_count >= PARTICIPANT_COUNT_VISIBLE_FROM else None
    can_edit = bool(registered and phase == "open" and not story)
    return {
        "phase": phase,
        "open": phase == "open",
        "ended": phase == "ended",
        "starts_at": starts.isoformat(),
        "ends_at": ends.isoformat(),
        "registered": registered,
        "instagram": entry["instagram_nick"] if entry else None,
        "can_edit_nick": can_edit,
        "chances": chances_for(registered=registered, kk=kk, story=story),
        "max_chances": MAX_CHANCES,
        "participant_count": visible_count,
        "participant_count_raw": participant_count,
        "tasks": {
            "join": {"done": registered, "chances": JOIN_CHANCES},
            "kk": {"done": kk, "chances": KK_CHANCES},
            "story": {"done": story, "chances": STORY_CHANCES},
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
    entry = await _entry_by_client(session, client_id)
    if entry is not None:
        entry = await _credit_kk_if_needed(session, entry, now=current)
    count = await _participant_count(session)
    payload = _state_payload(entry, now=current, participant_count=count)
    payload["telegram_id"] = int(telegram_id)
    return payload


async def register_instagram(
    session: AsyncSession,
    *,
    client_id: int,
    telegram_id: int,
    raw_nick: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    current = _aware(now)
    _require_open(current)
    nick = normalize_instagram_nick(raw_nick)
    entry = await _entry_by_client(session, client_id)
    taken = await _entry_by_nick(session, nick)
    if taken is not None and int(taken["client_id"]) != int(client_id):
        raise GiveawayError(_TAKEN, status=409)
    try:
        if entry is None:
            await session.execute(
                text(
                    """
                    INSERT INTO glide_giveaway_entries (client_id, telegram_id, instagram_nick, registered_at)
                    VALUES (:cid, :tid, :nick, :now)
                    """
                ),
                {"cid": int(client_id), "tid": int(telegram_id), "nick": nick, "now": current},
            )
        else:
            if entry.get("story_confirmed_at") is not None and entry["instagram_nick"] != nick:
                raise GiveawayError(_LOCKED, status=409)
            await session.execute(
                text(
                    """
                    UPDATE glide_giveaway_entries
                    SET instagram_nick = :nick
                    WHERE client_id = :cid
                    """
                ),
                {"nick": nick, "cid": int(client_id)},
            )
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise GiveawayError(_TAKEN, status=409) from exc
    return await get_giveaway_state(session, client_id=client_id, telegram_id=telegram_id, now=current)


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
    kk = entry.get("kk_credited_at") is not None
    return {
        "telegram_id": int(entry["telegram_id"]),
        "instagram": entry["instagram_nick"],
        "already": already,
        "chances": chances_for(registered=True, kk=kk, story=True),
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
    kk = entry.get("kk_credited_at") is not None
    return {
        "telegram_id": int(entry["telegram_id"]),
        "instagram": entry["instagram_nick"],
        "chances": chances_for(registered=True, kk=kk, story=False),
    }


async def export_tickets(session: AsyncSession, *, now: datetime | None = None) -> dict[str, Any]:
    current = _aware(now)
    rows = (
        await session.execute(
            text(
                """
                SELECT id, client_id, telegram_id, kk_credited_at
                FROM glide_giveaway_entries
                WHERE kk_credited_at IS NULL
                """
            )
        )
    ).mappings()
    for row in rows:
        await _credit_kk_if_needed(session, dict(row), now=current)

    entries = (
        await session.execute(
            text(
                """
                SELECT telegram_id, instagram_nick, registered_at, kk_credited_at, story_confirmed_at
                FROM glide_giveaway_entries
                ORDER BY registered_at ASC, id ASC
                """
            )
        )
    ).mappings()
    participants: list[dict[str, Any]] = []
    next_ticket = 1
    for row in entries:
        kk = row["kk_credited_at"] is not None
        story = row["story_confirmed_at"] is not None
        chances = chances_for(registered=True, kk=kk, story=story)
        ticket_from = next_ticket
        ticket_to = next_ticket + chances - 1
        next_ticket = ticket_to + 1
        participants.append(
            {
                "telegram_id": int(row["telegram_id"]),
                "instagram": row["instagram_nick"],
                "join": True,
                "kk": kk,
                "story": story,
                "chances": chances,
                "ticket_from": ticket_from,
                "ticket_to": ticket_to,
                "tickets": f"{ticket_from}-{ticket_to}" if ticket_from != ticket_to else str(ticket_from),
            }
        )
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        ["telegram_id", "instagram", "join", "kk", "story", "chances", "ticket_from", "ticket_to", "tickets"]
    )
    for item in participants:
        writer.writerow(
            [
                item["telegram_id"],
                item["instagram"],
                int(item["join"]),
                int(item["kk"]),
                int(item["story"]),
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
