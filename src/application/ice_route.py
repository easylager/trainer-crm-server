"""Ледовый маршрут. Часы и счётчики принадлежат серверу, GPS не сохраняется."""

from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from math import cos, hypot, radians

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.ice_route_catalog import RINKS, THRESHOLDS, Rink, Venue, route_venues
from src.application.ice_session_use_cases import CLIENT_ICE_SESSION_KINDS, STATUS_ACTIVE, resolve_arena_timezone
from src.shared.ice_route_checkin import CHECKIN_AFTER_END, CHECKIN_BEFORE_START, checkin_from, checkin_until

_MIN_TRAINING = timedelta(minutes=30)
_MAX_TRAINING = timedelta(minutes=180)
_NEIGHBOURS = {5: 11, 11: 5}  # route positions of the speed oval and Minsk Arena


class CheckinError(ValueError):
    """Stable error code for the Mini App."""


def _now() -> datetime:
    return datetime.now(UTC)


def _window(start: datetime) -> dict:
    start = start.astimezone(UTC)
    return {"started_at": start, "confirm_from": start + _MIN_TRAINING, "expires_at": start + _MAX_TRAINING}


def _reward(rink: Rink, threshold: int) -> dict:
    return {
        "threshold": threshold,
        "title": rink.rewards[THRESHOLDS.index(threshold)],
        "file": f"badges/{rink.id:02d}/{threshold:02d}.svg",
    }


def _badge(rink: Rink, threshold: int, awarded_at: datetime) -> dict:
    return {**_reward(rink, threshold), "awarded_at": awarded_at}


# Расписание обычно действует до конца сеанса. Если оно действовало в конце,
# даём ещё немного времени на отметку визита. Аннулированные раньше сеансы не возвращаем.
_VISIBLE_SESSIONS = """
    SELECT id, arena_id, kind, starts_at_utc, ends_at_utc, hall
    FROM ice_sessions
    WHERE status = :active AND kind = ANY(:kinds) AND ends_at_utc > :ended_after
      AND (
        valid_until IS NULL OR valid_until >= :now
        OR valid_until >= ends_at_utc
      )
"""


def _session_params(now: datetime) -> dict:
    return {
        "active": STATUS_ACTIVE,
        "kinds": list(CLIENT_ICE_SESSION_KINDS),
        "now": now,
        "ended_after": now - CHECKIN_AFTER_END,
    }


async def summary(session: AsyncSession, account_key: int) -> dict:
    rows = (
        await session.execute(
            text("""
                SELECT b.rink_id, max(b.threshold) AS threshold, count(*) AS badges,
                       (SELECT count(*) FROM ice_route_visits v
                        WHERE v.account_key = b.account_key AND v.rink_id = b.rink_id) AS visits
                FROM ice_route_badges b
                WHERE b.account_key = :account
                GROUP BY b.rink_id, b.account_key
                ORDER BY max(b.awarded_at) DESC, b.rink_id
            """),
            {"account": account_key},
        )
    ).all()
    # The first badge is minted atomically with the first visit.
    return {
        "visits": sum(row.visits for row in rows),
        "rinks_unlocked": len(rows),
        "badges_unlocked": sum(row.badges for row in rows),
        "rinks_total": len(RINKS),
        "badges_total": len(RINKS) * len(THRESHOLDS),
        "preview": [
            {"file": f"badges/{row.rink_id:02d}/{row.threshold:02d}.svg", "visits": row.visits} for row in rows
        ],
    }


async def ice_route(session: AsyncSession, account_key: int, *, only_arena: int | None = None) -> dict:
    now = _now()
    venues = await route_venues(session)
    if only_arena is not None:
        venues = {key: v for key, v in venues.items() if v.arena_id == only_arena}
        if not venues:
            return {"server_time": now, "rinks": []}
    schedules = defaultdict(list)
    visible = [v.arena_id for v in venues.values() if v.schedule_mode != "season_closed"]
    slots = await session.execute(
        text(_VISIBLE_SESSIONS + """
                AND arena_id = ANY(:arenas) AND starts_at_utc < :until
                ORDER BY starts_at_utc, id
            """),
        {**_session_params(now), "arenas": visible, "until": now + timedelta(days=7)},
    )
    for slot in slots:
        schedules[slot.arena_id].append(
            {
                "session_id": slot.id,
                "kind": slot.kind,
                "starts_at": slot.starts_at_utc,
                "ends_at": slot.ends_at_utc,
                "checkin_from": checkin_from(slot.starts_at_utc),
                "checkin_until": checkin_until(slot.ends_at_utc),
                "active_now": checkin_from(slot.starts_at_utc) <= now < checkin_until(slot.ends_at_utc),
                "hall": slot.hall,
            }
        )

    counts: dict = dict(
        (
            await session.execute(
                text("""
                    SELECT rink_id, count(*) FROM ice_route_visits WHERE account_key = :account GROUP BY rink_id
                """),
                {"account": account_key},
            )
        ).all()
    )
    pending: dict = dict(
        (
            await session.execute(
                text("""
                    SELECT arena_id, started_at FROM ice_route_pending_trainings
                    WHERE account_key = :account AND started_at BETWEEN :earliest AND :now
                """),
                {"account": account_key, "earliest": now - _MAX_TRAINING, "now": now},
            )
        ).all()
    )
    awards = defaultdict(list)
    for badge in await session.execute(
        text("""
            SELECT rink_id, threshold, awarded_at FROM ice_route_badges
            WHERE account_key = :account ORDER BY threshold
        """),
        {"account": account_key},
    ):
        awards[badge.rink_id].append(badge)

    counted_slots: set = set()
    counted_ids: set = set()
    trained: dict[int, date] = {}
    for visit in await session.execute(
        text("""
            SELECT rink_id, ice_session_id, session_start, session_kind, training_date FROM ice_route_visits
            WHERE account_key = :account AND visited_at >= :since
        """),
        {"account": account_key, "since": now - timedelta(days=2)},
    ):
        if visit.training_date is not None:
            trained[visit.rink_id] = max(visit.training_date, trained.get(visit.rink_id, visit.training_date))
        else:
            counted_ids.add(visit.ice_session_id)
            counted_slots.add((visit.rink_id, visit.session_start, visit.session_kind))

    rinks = []
    for rink in RINKS:
        venue = venues.get(rink.id)
        if only_arena is not None and not venue:
            continue
        arena_id = venue.arena_id if venue else None
        sessions = schedules[arena_id]
        for item in sessions:
            item["counted"] = (
                item["session_id"] in counted_ids or (rink.id, item["starts_at"], item["kind"]) in counted_slots
            )
        today = now.astimezone(resolve_arena_timezone(venue.timezone)).date() if venue else None
        rinks.append(
            {
                "rink_id": rink.id,
                "arena_id": arena_id,
                "city": rink.city,
                "name": rink.name,
                "address": venue.address if venue and venue.address else rink.address,
                "url": rink.url,
                "center": venue.center if venue else None,
                "sessions": sessions,
                "training_counted": today is not None and trained.get(rink.id) == today,
                "visits": counts.get(rink.id, 0),
                "rewards": [_reward(rink, t) for t in THRESHOLDS],
                "badges": [_badge(rink, b.threshold, b.awarded_at) for b in awards[rink.id]],
                "pending_training": _window(pending[arena_id]) if arena_id in pending else None,
            }
        )
    return {"server_time": now, "rinks": rinks}


def _check_point(venue: Venue, neighbour: Venue | None, latitude: float, longitude: float, accuracy: float) -> None:
    def distance(center: tuple[float, float]) -> float:
        lat, lon = center
        return hypot((latitude - lat) * 111300, (longitude - lon) * 111300 * cos(radians(lat)))

    if not venue.center:
        raise CheckinError("missing_coordinates")
    if not 0 < accuracy <= 100:
        raise CheckinError("poor_accuracy")
    meters = distance(venue.center)
    if not meters + min(accuracy, 50) <= 300:
        raise CheckinError("outside_rink")
    # The neighbouring rinks stand about 140 m apart, so the margin stays small enough for indoor fixes.
    if neighbour and neighbour.center and meters + min(accuracy, 30) >= distance(neighbour.center):
        raise CheckinError("ambiguous_arena")


async def _check_travel(session: AsyncSession, account: int, venue: Venue, now: datetime) -> None:
    # Only public rink centres and server times, never the user's GPS fix.
    last = (
        await session.execute(
            text("""
                SELECT a.latitude, a.longitude, recent.at_time
                FROM (
                    SELECT arena_id, visited_at AS at_time FROM ice_route_visits WHERE account_key = :account
                    UNION ALL
                    SELECT arena_id, started_at FROM ice_route_pending_trainings WHERE account_key = :account
                ) recent
                JOIN arenas a ON a.id = recent.arena_id
                WHERE recent.arena_id <> :arena AND a.latitude IS NOT NULL AND a.longitude IS NOT NULL
                ORDER BY recent.at_time DESC LIMIT 1
            """),
            {"account": account, "arena": venue.arena_id},
        )
    ).first()
    if not last or not venue.center:
        return
    lat, lon = venue.center
    metres = hypot((lat - last.latitude) * 111300, (lon - last.longitude) * 111300 * cos(radians(lat)))
    # Allow both 300 m check-in radii and a generous 250 km/h between venues.
    if metres > 600 + max(0, (now - last.at_time).total_seconds()) * 250 / 3.6:
        raise CheckinError("impossible_travel")


async def _training(
    session: AsyncSession, venue: Venue, rink_id: int, account: int, now: datetime, today: date
) -> dict | None:
    key = {"account": account, "arena": venue.arena_id}
    if await session.scalar(
        text("""
            SELECT 1 FROM ice_route_visits
            WHERE account_key = :account AND rink_id = :rink AND training_date = :today
        """),
        {"account": account, "rink": rink_id, "today": today},
    ):
        raise CheckinError("training_already_counted")

    start = await session.scalar(
        text("""
            SELECT started_at FROM ice_route_pending_trainings
            WHERE account_key = :account AND arena_id = :arena
        """),
        key,
    )
    if start is None or now - start > _MAX_TRAINING or now < start:
        await session.execute(
            text("""
                INSERT INTO ice_route_pending_trainings (account_key, arena_id, started_at)
                VALUES (:account, :arena, :now)
                ON CONFLICT (account_key, arena_id) DO UPDATE SET started_at = excluded.started_at
            """),
            {**key, "now": now},
        )
        return _window(now)
    if now - start < _MIN_TRAINING:
        return _window(start)

    await session.execute(
        text("""
            DELETE FROM ice_route_pending_trainings WHERE account_key = :account AND arena_id = :arena
        """),
        key,
    )
    return None


async def _mass_session(
    session: AsyncSession, venue: Venue, now: datetime, measured_at: datetime, session_id: int | None
) -> tuple[int, datetime, str]:
    if venue.schedule_mode == "season_closed":
        raise CheckinError("no_active_session")
    slot = (
        await session.execute(
            text(_VISIBLE_SESSIONS + """
                    AND arena_id = :arena AND starts_at_utc <= :latest_start
                    AND starts_at_utc <= :latest_measured_start
                    AND (CAST(:slot AS integer) IS NULL OR id = :slot)
                    ORDER BY CASE
                        WHEN starts_at_utc <= :now AND ends_at_utc > :now THEN 0
                        WHEN starts_at_utc > :now THEN 1
                        ELSE 2
                    END, starts_at_utc, id
                    LIMIT 1 FOR SHARE
                """),
            {
                **_session_params(now),
                "arena": venue.arena_id,
                "slot": session_id,
                "latest_start": now + CHECKIN_BEFORE_START,
                "latest_measured_start": measured_at + CHECKIN_BEFORE_START,
            },
        )
    ).first()
    if not slot or measured_at < checkin_from(slot.starts_at_utc):
        raise CheckinError("no_active_session")
    return slot.id, slot.starts_at_utc, slot.kind


async def checkin(
    session: AsyncSession,
    account_key: int,
    *,
    arena_id: int,
    mode: str,
    latitude: float,
    longitude: float,
    accuracy: float,
    measured_at: datetime,
    session_id: int | None,
) -> dict:
    # Serialize even the first measurement and concurrent mass/training awards.
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"ice-route:{account_key}"},
    )
    now = _now()
    # Часы телефона могут спешить на десятки секунд: пускаем замер до минуты вперёд.
    if not -timedelta(seconds=60) <= now - measured_at <= timedelta(seconds=60):
        raise CheckinError("stale_location")
    venues = await route_venues(session)
    rink = next((r for r in RINKS if r.id in venues and venues[r.id].arena_id == arena_id), None)
    if not rink:
        raise CheckinError("unknown_arena")
    venue = venues[rink.id]
    neighbour = venues.get(_NEIGHBOURS.get(rink.id, -1))
    _check_point(venue, neighbour, latitude, longitude, accuracy)

    await _check_travel(session, account_key, venue, now)
    training_date = session_start = session_kind = None
    if mode == "training":
        if session_id is not None:
            raise CheckinError("unexpected_session")
        training_date = now.astimezone(resolve_arena_timezone(venue.timezone)).date()
        if window := await _training(session, venue, rink.id, account_key, now, training_date):
            return {"status": "pending", "pending_training": window}
    else:
        session_id, session_start, session_kind = await _mass_session(session, venue, now, measured_at, session_id)

    key = {"account": account_key, "arena": arena_id, "rink": rink.id}
    visit = await session.scalar(
        text("""
            INSERT INTO ice_route_visits
                (account_key, arena_id, rink_id, visited_at, ice_session_id, training_date, session_start, session_kind)
            VALUES (:account, :arena, :rink, :now, :slot, :day, :start, :kind)
            ON CONFLICT DO NOTHING RETURNING id
        """),
        {**key, "now": now, "slot": session_id, "day": training_date, "start": session_start, "kind": session_kind},
    )
    if visit is None:
        raise CheckinError("training_already_counted" if training_date else "session_already_counted")

    count = await session.scalar(
        text("""
            SELECT count(*) FROM ice_route_visits WHERE account_key = :account AND rink_id = :rink
        """),
        key,
    )
    award = None
    if count in THRESHOLDS:
        inserted = await session.scalar(
            text("""
                INSERT INTO ice_route_badges (account_key, arena_id, rink_id, threshold, awarded_at)
                VALUES (:account, :arena, :rink, :threshold, :now)
                ON CONFLICT (account_key, rink_id, threshold) DO NOTHING
                RETURNING threshold
            """),
            {**key, "now": now, "threshold": count},
        )
        if inserted is not None:
            award = _badge(rink, count, now)
    return {"status": "counted", "visits": count, "new_badge": award, "session_id": session_id}
