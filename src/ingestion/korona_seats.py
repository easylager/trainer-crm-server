"""Остаток мест «Замка» с кассы koronaticket, без страницы ТЦ.

Расписание по-прежнему читает tczamok.by. Цифра мест оттуда не зависит:
если сайт ТЦ не открылся, кассу всё равно спрашиваем своим шагом.
Конфиг прод-задания (poll_minutes, requires_by_egress) этот шаг не меняет.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Sequence

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.session_load import (
    CLOSED_SEAT_LABEL,
    is_cash_seat_note,
    seat_check_is_fresh,
)
from src.ingestion.freshness import DAY_END_HOUR, DAY_START_HOUR, MINSK_TZ
from src.ingestion.ice_sales_snapshots import record_korona_sales_if_changed
from src.ingestion.jobs import config_requires_by_egress
from src.ingestion.koronaticket_rink import (
    KoronaRinkSession,
    format_capacity_note,
    parse_rink_nuxt_html,
)
from src.ingestion.publish_horizon import publish_timezone
from src.ingestion.source_io import egress_proxy, fetch_http_text

logger = logging.getLogger(__name__)

PARSER_KEY = "zamok_html_v1"
DEFAULT_RINK_URL = "https://koronaticket.by/rink"
HOT_POLL = timedelta(minutes=2)
DAY_POLL = timedelta(minutes=5)
NIGHT_POLL = timedelta(minutes=15)
SOON_WINDOW = timedelta(hours=2)
STALE_ALERT_AFTER = timedelta(minutes=30)
_ALERT_KEY = "zamok_seats"
_KORONA_FIXTURE = "korona-rink.html"
_UNSET = object()

_JOBS = text("""
    SELECT id, arena_id, config
    FROM ice_parser_jobs
    WHERE parser_key = :parser_key
      AND is_enabled
    ORDER BY id
    """)

_POLL_ROW = text("""
    SELECT last_attempt_at, last_ok_at, last_error, outage_since
    FROM ice_ticket_polls
    WHERE arena_id = :arena_id
    """)

_UPSERT_POLL = text("""
    INSERT INTO ice_ticket_polls (
        arena_id, last_attempt_at, last_ok_at, last_error, outage_since
    )
    VALUES (:arena_id, :attempt, :ok, :error, :outage_since)
    ON CONFLICT (arena_id) DO UPDATE SET
        last_attempt_at = EXCLUDED.last_attempt_at,
        last_ok_at = EXCLUDED.last_ok_at,
        last_error = EXCLUDED.last_error,
        outage_since = EXCLUDED.outage_since
    """)

_SOON = text("""
    SELECT 1
    FROM ice_sessions
    WHERE arena_id = :arena_id
      AND status = 'active'
      AND kind IN ('public_skate', 'open_ice')
      AND starts_at_utc > :now
      AND starts_at_utc <= :until
    LIMIT 1
    """)

_OPEN_SESSIONS = text("""
    SELECT local_date, starts_at_local, capacity_note
    FROM ice_sessions
    WHERE arena_id = :arena_id
      AND status = 'active'
      AND kind IN ('public_skate', 'open_ice')
      AND starts_at_utc > :now
    """)

_WRITE_NOTE = text("""
    UPDATE ice_sessions
    SET capacity_note = :note,
        capacity_checked_at = :checked_at
    WHERE arena_id = :arena_id
      AND local_date = :local_date
      AND starts_at_local = :starts_at_local
      AND status = 'active'
      AND kind IN ('public_skate', 'open_ice')
    """)

_OPS = text("SELECT state FROM ice_ops_alerts WHERE key = :key")

_UPSERT_OPS = text("""
    INSERT INTO ice_ops_alerts (key, state, changed_at, sent_at)
    VALUES (:key, :state, :now, :now)
    ON CONFLICT (key) DO UPDATE SET
        state = EXCLUDED.state,
        changed_at = EXCLUDED.changed_at,
        sent_at = EXCLUDED.sent_at
    """)


@dataclass(frozen=True)
class OpenSession:
    local_date: date
    starts_at_local: str
    capacity_note: str | None


@dataclass(frozen=True)
class SeatWrite:
    local_date: date
    starts_at_local: str
    capacity_note: str


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _hhmm(value: time | datetime | str) -> str:
    if isinstance(value, datetime):
        return value.strftime("%H:%M")
    if isinstance(value, time):
        return value.strftime("%H:%M")
    text_val = str(value or "").strip()
    return text_val[:5]


def korona_poll_interval(now: datetime, *, session_within_2h: bool) -> timedelta:
    """Днём около 5 минут. За 2 часа до сеанса и в выходные чаще, раз в 2–3 минуты."""
    local = _as_utc(now).astimezone(MINSK_TZ)
    if local.weekday() >= 5 or session_within_2h:
        return HOT_POLL
    if DAY_START_HOUR <= local.hour < DAY_END_HOUR:
        return DAY_POLL
    return NIGHT_POLL


def poll_is_due(last_attempt: datetime | None, now: datetime, *, interval: timedelta) -> bool:
    if last_attempt is None:
        return True
    return _as_utc(now) - _as_utc(last_attempt) >= interval


def is_daytime(now: datetime) -> bool:
    local = _as_utc(now).astimezone(MINSK_TZ)
    return DAY_START_HOUR <= local.hour < DAY_END_HOUR


def plan_seat_writes(
    open_sessions: Sequence[OpenSession],
    korona: Sequence[KoronaRinkSession],
) -> list[SeatWrite]:
    """Что записать после удачного ответа кассы.

    Сеанс, который касса больше не отдаёт, но который она уже подтверждала
    и который попадает в даты этого ответа, закрываем. Пустой ответ сюда
    не приходит: им нельзя стереть все остатки.
    """
    by_key = {(session.local_date, session.starts_at_local): session for session in korona}
    if not by_key:
        return []
    dates = {session.local_date for session in korona}
    first, last = min(dates), max(dates)
    writes: list[SeatWrite] = []
    for row in open_sessions:
        start = _hhmm(row.starts_at_local)
        found = by_key.get((row.local_date, start))
        if found is not None:
            writes.append(
                SeatWrite(
                    local_date=row.local_date,
                    starts_at_local=start,
                    capacity_note=format_capacity_note(
                        found.remaining, is_available=found.is_available
                    ),
                )
            )
            continue
        if (
            is_cash_seat_note(row.capacity_note)
            and first <= row.local_date <= last
        ):
            writes.append(
                SeatWrite(
                    local_date=row.local_date,
                    starts_at_local=start,
                    capacity_note=CLOSED_SEAT_LABEL,
                )
            )
    return writes


def seats_alert_transition(
    *,
    last_ok: datetime | None,
    outage_since: datetime | None,
    now: datetime,
    state: str | None,
) -> str | None:
    """'stale' или 'ok', если админу пора написать. None значит молчать.

    Часы идут от последнего удачного ответа. Пока удачного не было, отсчёт
    начинается с первой неудачи и не сбрасывается следующими попытками.
    """
    fresh = seat_check_is_fresh(last_ok, now, max_age=STALE_ALERT_AFTER)
    if fresh:
        return "ok" if state == "stale" else None
    if not is_daytime(now):
        return None
    anchor = last_ok or outage_since
    if anchor is None or _as_utc(now) - _as_utc(anchor) < STALE_ALERT_AFTER:
        return None
    if state == "stale":
        return None
    return "stale"


def alert_text(kind: str) -> str:
    if kind == "ok":
        return (
            "Касса Замка снова отвечает. Остаток мест обновился, "
            "число на сайте и в мини-аппе можно показывать."
        )
    return (
        "Касса Замка молчит. Остаток мест днём не обновлялся дольше 30 минут, "
        "поэтому число мест скрыто: на странице катка, в городе, в «Лёд рядом», "
        "в мини-аппе и в тексте бота остаётся шкала загрузки и кнопка кассы."
    )


def _config(raw: Any) -> dict[str, Any]:
    return raw if isinstance(raw, dict) else {}


def _korona_url(config: dict[str, Any]) -> str:
    return str(config.get("korona_tickets_url") or DEFAULT_RINK_URL)


async def _save_poll(
    session: AsyncSession,
    *,
    arena_id: int,
    attempt: datetime,
    ok: datetime | None,
    error: str | None,
    outage_since: datetime | None,
) -> None:
    await session.execute(
        _UPSERT_POLL,
        {
            "arena_id": arena_id,
            "attempt": attempt,
            "ok": ok,
            "error": (error or "")[:500] or None,
            "outage_since": outage_since,
        },
    )


async def _poll_one(
    session: AsyncSession,
    *,
    arena_id: int,
    config: dict[str, Any],
    now: datetime,
    proxy_url: str | None,
) -> None:
    previous = (await session.execute(_POLL_ROW, {"arena_id": arena_id})).one_or_none()
    previous_ok = previous.last_ok_at if previous is not None else None
    previous_outage = previous.outage_since if previous is not None else None
    # Пока касса ни разу не ответила, запоминаем начало тишины и не двигаем его.
    outage_since = (previous_outage or now) if previous_ok is None else None
    fixture_dir = config.get("fixture_dir")
    try:
        if fixture_dir:
            path = Path(str(fixture_dir)) / _KORONA_FIXTURE
            if not path.is_file():
                await _save_poll(
                    session,
                    arena_id=arena_id,
                    attempt=now,
                    ok=previous_ok,
                    error="korona_fixture_missing",
                    outage_since=outage_since,
                )
                return
            korona = parse_rink_nuxt_html(path.read_text(encoding="utf-8"))
        else:
            if config_requires_by_egress(config) and not proxy_url:
                await _save_poll(
                    session,
                    arena_id=arena_id,
                    attempt=now,
                    ok=previous_ok,
                    error="requires_by_egress",
                    outage_since=outage_since,
                )
                return
            url = _korona_url(config)
            proxy = proxy_url if config_requires_by_egress(config) else None
            with egress_proxy(proxy):
                html = await fetch_http_text(url)
            korona = parse_rink_nuxt_html(html)
    except Exception as exc:  # noqa: BLE001 — касса не должна ронять остальные арены
        logger.warning("korona seats fetch failed arena_id=%s", arena_id, exc_info=True)
        await _save_poll(
            session,
            arena_id=arena_id,
            attempt=now,
            ok=previous_ok,
            error=f"{type(exc).__name__}: {exc}",
            outage_since=outage_since,
        )
        return
    if not korona:
        await _save_poll(
            session,
            arena_id=arena_id,
            attempt=now,
            ok=previous_ok,
            error="korona_empty",
            outage_since=outage_since,
        )
        return
    rows = (await session.execute(_OPEN_SESSIONS, {"arena_id": arena_id, "now": now})).all()
    open_sessions = [
        OpenSession(
            local_date=row.local_date,
            starts_at_local=_hhmm(row.starts_at_local),
            capacity_note=row.capacity_note,
        )
        for row in rows
    ]
    for write in plan_seat_writes(open_sessions, korona):
        hour, minute = (int(part) for part in write.starts_at_local.split(":"))
        await session.execute(
            _WRITE_NOTE,
            {
                "arena_id": arena_id,
                "note": write.capacity_note,
                "checked_at": now,
                "local_date": write.local_date,
                "starts_at_local": time(hour, minute),
            },
        )
    await record_korona_sales_if_changed(
        session,
        arena_id=arena_id,
        korona_sessions=korona,
        observed_at=now,
        timezone_name=publish_timezone(config),
    )
    await _save_poll(
        session, arena_id=arena_id, attempt=now, ok=now, error=None, outage_since=None
    )


async def _maybe_alert(
    session: AsyncSession,
    *,
    arena_id: int,
    now: datetime,
    sender: Callable[..., Awaitable[bool | None]],
) -> str | None:
    poll = (await session.execute(_POLL_ROW, {"arena_id": arena_id})).one_or_none()
    last_ok = poll.last_ok_at if poll is not None else None
    outage_since = poll.outage_since if poll is not None else None
    key = f"{_ALERT_KEY}:{arena_id}"
    state = (await session.execute(_OPS, {"key": key})).scalar()
    kind = seats_alert_transition(
        last_ok=last_ok,
        outage_since=outage_since,
        now=now,
        state=str(state) if state else None,
    )
    if kind is None:
        return None
    delivered = await sender(alert_text(kind), event="zamok seats")
    if delivered is False:
        return None
    await session.execute(_UPSERT_OPS, {"key": key, "state": kind, "now": now})
    return kind


async def tick_korona_seats(
    session: AsyncSession,
    *,
    now: datetime,
    sender: Callable[..., Awaitable[bool | None]] | None = None,
    proxy_url: str | None | object = _UNSET,
) -> list[str]:
    """Опросить кассу, если подошёл срок, и при долгой тишине днём написать админу."""
    from src.ingestion.alerts import send_ice_health_to_admins
    from src.shared.config import get_settings

    notify = sender or send_ice_health_to_admins
    if proxy_url is _UNSET:
        proxy_url = get_settings().by_egress_proxy_url
    if proxy_url is not None and not isinstance(proxy_url, str):
        proxy_url = None
    sent: list[str] = []
    jobs = (await session.execute(_JOBS, {"parser_key": PARSER_KEY})).all()
    for job in jobs:
        config = _config(job.config)
        arena_id = int(job.arena_id)
        poll = (await session.execute(_POLL_ROW, {"arena_id": arena_id})).one_or_none()
        soon = (
            await session.execute(
                _SOON,
                {"arena_id": arena_id, "now": now, "until": now + SOON_WINDOW},
            )
        ).first()
        interval = korona_poll_interval(now, session_within_2h=soon is not None)
        last_attempt = poll.last_attempt_at if poll is not None else None
        if poll_is_due(last_attempt, now, interval=interval):
            await _poll_one(
                session,
                arena_id=arena_id,
                config=config,
                now=now,
                proxy_url=proxy_url,
            )
        kind = await _maybe_alert(session, arena_id=arena_id, now=now, sender=notify)
        if kind:
            sent.append(kind)
    return sent
